"""Offline scene fixture: two 4 s shots and an independent 4 s ending."""

import shutil
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio

from config.settings import get_settings
from db.models import ConversationState, WebAsset, WebProject
from layers.L3_visual.providers.fake_scene import _video
from scripts.scene_demo import example
from services.generation import graph, scene_budget as budget, scene_store as store

PID = "SCENE5C"
ROOT = "/api/v1/web/projects/" + PID


@pytest.fixture(scope="session")
def sample_media(tmp_path_factory):
    root = tmp_path_factory.mktemp("shots")
    scene, frame = example()
    (root / "first.png").write_bytes(frame)
    (root / "shot.mp4").write_bytes(_video(scene, [0]))
    return root


async def seed(factory, root, sample, pid=PID, fresh=False):
    scene, frame = example()
    directory = Path(root) / pid
    directory.mkdir(parents=True)
    clips = []
    async with factory() as db:
        db.add(WebProject(id=pid, conversation_id=pid, status="completed", title="蓝色手冲杯"))
        await db.flush()
        for i in range(3):
            path = directory / f"{i}.mp4"
            shutil.copyfile(sample / "shot.mp4", path)
            db.add(WebAsset(project_id=pid, kind="video", rel_path=path.relative_to(root).as_posix()))
            c = dict(
                clip_no=i + 1,
                duration_sec=4,
                scene_id="cup" if i < 2 else "end",
                location="厨房",
                scene_summary=scene.shots[i].visual if i < 2 else "独立收尾",
                current_version=1,
                narration_segment=scene.shots[i].narration if i < 2 else "完成了。",
            )
            take = dict(
                n=1,
                script=graph.script_version(c),
                path=str(path),
                first_frame_source="chain",
                chained_from=1,
            )
            if i == 0 and fresh:
                take.update(first_frame_source="fresh")
            elif i != 1:
                pic = directory / f"{i}.png"
                pic.write_bytes(frame)
                db.add(WebAsset(project_id=pid, kind="image", rel_path=pic.relative_to(root).as_posix()))
                c.update(frame_options=[dict(n=1, path=str(pic))], frame_pick=1)
                take.update(first_frame_source="picked", visual={"frame_pick": 1})
            c["versions"] = [take]
            clips.append(c)
        review = dict(
            enriched_clips=clips,
            voice_key="offline",
            spent_cny=1.5,
            composed_from={"1": 1, "2": 1, "3": 1},
            final_version="original",
        )
        db.add(
            ConversationState(
                conversation_id=pid,
                payload={"completed_review": review, "last_video_path": clips[2]["versions"][0]["path"]},
            )
        )
        await db.commit()
    d = await store.create(pid, store.CreateBranch(request_id="baseline"))
    a, b, _ = d["scenes"]
    return await store.command(
        pid,
        d["branch_id"],
        store.sg.Command(request_id="merge", revision=1, action="merge", scene_id=a["id"], source_id=b["id"]),
    )


@pytest_asyncio.fixture
async def job(web_env, sample_media, monkeypatch):
    monkeypatch.setenv("WEB_FAKE_PIPELINE", "1")
    cfg = get_settings()
    monkeypatch.setattr(cfg, "scene_graph_workspaces", "default")
    monkeypatch.setattr(cfg, "scene_render_workspaces", "default")
    monkeypatch.setattr(cfg, "project_budget_cny", 0)
    d = await seed(web_env["session_factory"], web_env["output_dir"], sample_media)
    return dict(**web_env, bid=d["branch_id"], sid=d["scenes"][0]["id"], doc=d)


async def quotes(job, scope="new", transition="cut"):
    return await budget.preview(
        PID,
        job["bid"],
        job["sid"],
        budget.Options(revision=job["doc"]["revision"], scope=scope, transition=transition),
    )


def body(quote, **changes):
    fields = ("revision", "scene_id", "mode", "quote_id", "input_hash", "version", "scope", "transition")
    d = {k: quote[k] for k in fields}
    d.update(request_id=uuid4().hex, maximum_cny=quote["total_cny"])
    d.update(changes)
    return d


async def reserve(job, mode="per_shot", **changes):
    quote = (await quotes(job))[mode]
    return await budget.reserve(PID, job["bid"], budget.Confirm(**body(quote, **changes)))


async def order(client, bid, q):
    endpoint = "/compose" if q["mode"] == "compose" else "/renders"
    r = await client.post(f"{ROOT}/branches/{bid}{endpoint}", json=body(q))
    assert r.status_code == 200, r.text
    return (await client.get(f"{ROOT}/renders/{r.json()['order_id']}")).raise_for_status().json()
