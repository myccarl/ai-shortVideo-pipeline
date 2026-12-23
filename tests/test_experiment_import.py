import asyncio
import base64
import io
from uuid import uuid4

import pytest
from openpyxl import Workbook
from sqlalchemy import select

from db.models import ExperimentMetric, VideoMetric
from services.feedback import experiment_import as imp
from services.generation import experiment_delivery as pub
from tests.test_experiment_budget import batch_env  # noqa: F401
from tests.test_experiment_delivery import deliver, registration
from tests.test_review6b_independent import ids
from tests.test_review6b_round13 import pg_batch_env  # noqa: F401
from tests.test_web_api import web_env  # noqa: F401

HEADER = "作品ID,播放量,完播率,互动率"
SAMPLE = ["ITEM0,10000,32%,5%", "ITEM1,10000,35%,5.2%", "ITEM2,11000,41%,5.6%", "ITEM3,12000,33%,5%"]


async def prepare(env, monkeypatch, **overrides):
    for name in ("experiment_import_workspaces", "experiment_insight_workspaces"):
        monkeypatch.setattr(imp.experiments.get_settings(), name, "default")
    manifests = await deliver(env)
    return {k: await pub.register(*ids(env), registration(m, **overrides.get(k, {})))
            for k,m in manifests.items()}


def upload(lines=SAMPLE, header=HEADER, **opts):
    data = "\n".join([header,*lines]).encode()
    return imp.Upload(**{**dict(content=base64.b64encode(data).decode(), filename="sample.csv",
                                request_id=uuid4().hex, account="offline", platform="douyin",
                                observed_at="2026-10-04T10:00:00+08:00"), **opts})


async def confirm(env, req, **changes):
    preview = await imp.upload(*ids(env), req)
    command = req.model_copy(update={"credential": preview["credential"], **changes})
    return await imp.upload(*ids(env), command, confirm=True)


@pytest.mark.asyncio
async def test_same_title_exact_ids_corrections_undo_and_late_history(batch_env, monkeypatch):
    env = batch_env
    pubs = await prepare(env, monkeypatch)
    req = upload([line+",蓝杯" for line in SAMPLE], HEADER+",标题")
    preview = await imp.upload(*ids(env), req)
    assert [r["label"] for r in preview["rows"]] == list("RABC")
    assert not await imp.history(*ids(env))
    async with env["sf"]() as db:
        assert not (await db.execute(select(ExperimentMetric))).first()
    assert (await confirm(env, req))["inserted"] == 4
    assert (await confirm(env, upload(list(reversed(SAMPLE)),filename="renamed.csv")))["inserted"] == 0
    assert (await confirm(env, upload([SAMPLE[2].replace("11000","9900")],
                  observed_at="2026-10-03T02:00:00Z")))["inserted"] == 1
    correction = upload([SAMPLE[1],SAMPLE[2].replace("41%", "42%"),SAMPLE[3]], observed_at="2026-10-04T02:00:00Z")
    assert [row["state"] for row in (await imp.upload(*ids(env),correction))["rows"]] == ["duplicate","conflict","duplicate"]
    assert not (await confirm(env,correction))["inserted"]
    result = await confirm(env,correction.model_copy(update={"request_id":"fix"}), corrections=[3], reason="平台纠错")
    assert result["inserted"] == 1 and result["snapshots"][0]["revision"] == 2
    assert result["snapshots"][0]["publication_id"] == pubs["B"]["id"]
    await imp.undo(*ids(env), imp.Undo(import_id=result["import_id"],request_id="undo",reason="更正撤回"))
    assert not (await confirm(env,upload()))["inserted"]
    async with env["sf"]() as db:
        assert not (await db.execute(select(VideoMetric))).first()


@pytest.mark.asyncio
async def test_rechecks_actor_bindings_conflicts_and_permissions(batch_env, monkeypatch):
    env = batch_env
    pubs = await prepare(env,monkeypatch)
    req = upload(["UNKNOWN,9,0,0",",0,0%,0%", "ITEM1,123,0,0", "ITEM1,124,0,0"],
                 mappings={2:pubs["A"]["id"],3:pubs["B"]["id"]})
    preview = await imp.upload(*ids(env),req)
    assert [row["state"] for row in preview["rows"]] == ["invalid","new","invalid","invalid"]
    assert preview["rows"][1]["metrics"]["views"] == 0
    assert preview["rows"][1]["match"] == "manual"
    assert (await confirm(env,upload(platform="other")))["inserted"] == 0
    assert (await confirm(env,upload(account="other")))["inserted"] == 0
    req = req.model_copy(update={"credential":preview["credential"]})
    with pytest.raises(imp.Conflict):
        await imp.upload(*ids(env),req.model_copy(update={"content":upload().content}),confirm=True)
    await pub.register(*ids(env),registration(pubs["B"]["manifest"], request_id="edited",
                       version=1, publication_id=pubs["B"]["id"], item_id="replacement",reason="编号纠错"))
    with pytest.raises(imp.Conflict):
        await imp.upload(*ids(env),req,confirm=True)
    monkeypatch.setattr(imp.experiments.get_settings(),"experiment_import_workspaces","")
    with pytest.raises(LookupError):
        await imp.upload(*ids(env),req,confirm=True)


def test_strict_parsing_and_missing_fields_are_not_zero():
    rows = imp.parse(upload(["ITEM,0,,不适用","1E+19,100,0.2,0", "X,-1,0.1,0", "Z,1,32,0", "Y,1.5,0,0"]))[2]
    assert rows[0]["metrics"]["views"] == 0 and rows[0]["metrics"]["completion_rate"] is None
    assert rows[0]["unavailable"] == ["engagement_rate"]
    assert all("reason" in r for r in rows[1:])
    with pytest.raises(ValueError):
        upload(observed_at="2026-10-04T10:00:00")
    fields = "作品ID,播放量,点赞,评论,分享,收藏"
    derived = imp.parse(upload(["ITEM1,100,1,2,3,4"],fields))[2][0]["metrics"]
    assert derived["engagement_rate"] == 0.1 and derived["engagement_source"] != "platform"


def test_excel_preserves_text_ids_rejects_lossy_numbers_and_formulas():
    book = Workbook()
    sheet = book.active
    sheet.append(HEADER.split(","))
    for item in ("000123456789012345678", 1234567890123456789, "=A1"):
        sheet.append([item,1,0.2,None])
    stream = io.BytesIO()
    book.save(stream)
    rows = imp.parse(upload(filename="test.xlsx",content=base64.b64encode(stream.getvalue()).decode()))[2]
    assert rows[0]["platform_item_id"] == "000123456789012345678"
    assert all("reason" in row for row in rows[1:])


@pytest.mark.asyncio
@pytest.mark.pg
async def test_pg_concurrent_imports_serialize(pg_batch_env,monkeypatch):
    env = pg_batch_env
    await prepare(env,monkeypatch)
    commands = []
    for req in (upload(),upload(list(reversed(SAMPLE)),filename="again.csv")):
        view = await imp.upload(*ids(env),req)
        commands.append(req.model_copy(update={"credential":view["credential"]}))
    results = await asyncio.gather(*(imp.upload(*ids(env),cmd,confirm=True) for cmd in commands))
    assert sorted(i["inserted"] for i in results) == [0,4]
    assert await imp.upload(*ids(env),commands[0],confirm=True) == results[0]
