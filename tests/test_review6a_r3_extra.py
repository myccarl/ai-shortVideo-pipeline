"""Review regressions for ed73164. Run in the same isolated environment as test_review6a_r2_extra."""
from hashlib import sha256
from pathlib import Path

import pytest

from config.settings import get_settings
from db.models import SceneBranchEvent, VideoRecord, WebAsset, WebProject
from services.feedback.ownership_audit import build_ownership_audit
from services.generation import scene_graph as sg
from services.generation.web_notifier import resolve_output_relative_path
from tests.test_experiment_contract import BASE, _counts, _payload, _sha, _variants, exp_env  # noqa: F401
from tests.test_review6a_r2_extra import _new_snapshot
from tests.test_web_api import web_env  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize("size,damage", [(512, "missing"), (513, "missing"), (513, "changed")])
async def test_review3_hidden_take_cannot_be_promised_when_unavailable(exp_env, monkeypatch, size, damage):
    monkeypatch.setenv("WEB_FAKE_PIPELINE", "1")
    monkeypatch.setattr(get_settings(), "scene_render_workspaces", "default")
    e = exp_env
    c, first, second = e["client"], e["shot1"], e["shot2"]

    def configure(db, doc):
        whole = e["output_dir"] / "P" / "whole.mp4"
        whole.write_bytes(b"valid-whole-8s")
        db.add(WebAsset(id="WH", project_id="P", rel_path="P/whole.mp4", kind="video"))
        item = doc["shots"][second]
        item["source"] = {}
        item["takes"]["1"].update(source={}, used_source={})
        scene = doc["scenes"][0]
        scene["whole"] = sg.whole_version(
            doc, scene, {"asset_id": "WH", "sha256": _sha(whole), "tail": sha256(b"tail").hexdigest()},
            render_id="w1", input_hash="h1", source_revision=2, model="offline-kling3",
            parameters={"audio": "off"}, latest={},
        )

    rev = await _new_snapshot(e, "review3-whole", configure)
    old = e["output_dir"] / "P" / "s2.mp4"
    if damage == "missing":
        old.unlink()
    else:
        old.write_bytes(b"replaced")
    body = _payload(e["branch_id"], rev, first, variants=_variants(first, visual="字" * size))
    before = await _counts(e["session_factory"])
    response = await c.post(BASE + "/preview", json=body)
    if response.status_code in (409, 422):
        assert before == await _counts(e["session_factory"])
        return
    assert response.status_code == 200, response.text
    preview = response.json()
    b = next(v for v in preview["variants"] if v["label"] == "B")
    create = await c.post(BASE, json={**body, "preview_hash": preview["preview_hash"], "request_id": "missing-take"})
    if create.status_code in (409, 422):
        assert not any(path["available"] for path in b["render_paths"].values())
        assert before == await _counts(e["session_factory"])
        return
    assert create.status_code == 200, create.text
    saved = next(v for v in create.json()["variants"] if v["label"] == "B")
    url = f"/api/v1/web/projects/P/branches/{saved['branch_id']}/scenes/{e['scene1_id']}/quote"
    response = await c.post(url, json={"revision": 1, "scope": "refresh", "transition": "cut"})
    assert response.status_code == 200
    q = response.json()
    for v in (b, saved):
        advertised = {mode for mode, path in v["render_paths"].items() if path["available"]}
        executable = {mode for mode in ("whole_scene", "per_shot") if not q[mode].get("unavailable")}
        invalid_reuse = [x["asset_id"] for x in v["reused_items"] if x.get("asset_id") == "V2"]
        assert advertised and advertised <= executable and not invalid_reuse, (advertised, executable, invalid_reuse)


@pytest.mark.asyncio
async def test_review3_output_prefixed_video_record_and_web_asset_resolve_to_the_same_file(exp_env, monkeypatch):
    e = exp_env
    root = e["output_dir"].resolve()
    monkeypatch.chdir(root.parent)
    monkeypatch.setattr(get_settings(), "output_dir", Path(root.name))
    stored = str(Path(root.name) / "P" / "cut.mp4")
    assert resolve_output_relative_path(stored) == "P/cut.mp4"
    assert Path(stored).resolve() == e["files"]["cut"].resolve()
    async with e["session_factory"]() as db:
        db.add(SceneBranchEvent(
            workspace_id="default", project_id="P", branch_id=e["branch_id"], revision=e["revision"],
            actor="tester", action="choose", request_id="choose-review3", request_hash="a" * 64,
            details={"name": "R", "final": {"asset_id": "FINAL", "sha256": _sha(e["files"]["cut"])}},
        ))
        db.add(VideoRecord(id="LOCALRECORD", title="同文件", video_path=stored))
        proj = await db.get(WebProject, "P")
        proj.last_video_id = "LOCALRECORD"
        await db.flush()
        audit = await build_ownership_audit(db)
        assert audit["summary"]["studio_matched_video_records"] == 1, audit["studio_without_video_record"]
        assert audit["summary"]["studio_adopted_without_video_record"] == 0


@pytest.mark.asyncio
async def test_review3_preview_then_damage_rejects_create_and_restore_reuses_valid_shot(exp_env, monkeypatch):
    monkeypatch.setenv("WEB_FAKE_PIPELINE", "1")
    monkeypatch.setattr(get_settings(), "scene_render_workspaces", "default")
    e = exp_env
    c, first, second = e["client"], e["shot1"], e["shot2"]

    def configure(db, doc):
        whole = e["output_dir"] / "P" / "whole.mp4"
        whole.write_bytes(b"valid-whole-8s")
        db.add(WebAsset(id="WH", project_id="P", rel_path="P/whole.mp4", kind="video"))
        item = doc["shots"][second]
        item["source"] = {}
        item["takes"]["1"].update(source={}, used_source={})
        scene = doc["scenes"][0]
        scene["whole"] = sg.whole_version(
            doc, scene, {"asset_id": "WH", "sha256": _sha(whole), "tail": sha256(b"tail").hexdigest()},
            render_id="w1", input_hash="h1", source_revision=2, model="offline-kling3",
            parameters={"audio": "off"}, latest={},
        )

    rev = await _new_snapshot(e, "review3-damage-restore", configure)
    body = _payload(e["branch_id"], rev, first, variants=_variants(first, visual="字" * 513))
    preview_res = await c.post(BASE + "/preview", json=body)
    assert preview_res.status_code == 200, preview_res.text
    preview = preview_res.json()
    b_preview = next(v for v in preview["variants"] if v["label"] == "B")
    assert b_preview["render_paths"]["whole_scene"]["available"] is False
    assert b_preview["render_paths"]["per_shot"]["available"] is True
    assert any(x.get("asset_id") == "V2" for x in b_preview["reused_items"])

    # Damage s2.mp4 AFTER preview: create must re-validate and refuse with zero DB writes.
    old = e["output_dir"] / "P" / "s2.mp4"
    backup = old.read_bytes()
    old.unlink()
    before = await _counts(e["session_factory"])
    damaged_res = await c.post(BASE, json={**body, "preview_hash": preview["preview_hash"], "request_id": "dmg-1"})
    assert damaged_res.status_code in (409, 422), damaged_res.text
    assert before == await _counts(e["session_factory"])

    # Restore s2.mp4: create succeeds and preserves reuse of independent V2 (never forced whole-scene redo).
    old.write_bytes(backup)
    ok_res = await c.post(BASE, json={**body, "preview_hash": preview["preview_hash"], "request_id": "dmg-2"})
    assert ok_res.status_code == 200, ok_res.text
    saved_b = next(v for v in ok_res.json()["variants"] if v["label"] == "B")
    assert saved_b["render_paths"]["per_shot"]["available"] is True
    assert any(x.get("asset_id") == "V2" for x in saved_b["reused_items"])


@pytest.mark.asyncio
async def test_review3_chained_hidden_take_missing_is_rejected(exp_env, monkeypatch):
    monkeypatch.setenv("WEB_FAKE_PIPELINE", "1")
    monkeypatch.setattr(get_settings(), "scene_render_workspaces", "default")
    e = exp_env
    c, first, second = e["client"], e["shot1"], e["shot2"]

    def configure(db, doc):
        whole = e["output_dir"] / "P" / "whole.mp4"
        whole.write_bytes(b"valid-whole-8s")
        db.add(WebAsset(id="WH2", project_id="P", rel_path="P/whole.mp4", kind="video"))
        # Keep second shot chained to first shot.
        doc["shots"][second]["source"] = {"shot": first}
        scene = doc["scenes"][0]
        scene["whole"] = sg.whole_version(
            doc, scene, {"asset_id": "WH2", "sha256": _sha(whole), "tail": sha256(b"tail").hexdigest()},
            render_id="w2", input_hash="h2", source_revision=2, model="offline-kling3",
            parameters={"audio": "off"}, latest={},
        )

    rev = await _new_snapshot(e, "review3-chained-missing", configure)
    (e["output_dir"] / "P" / "s2.mp4").unlink()
    body = _payload(e["branch_id"], rev, first, variants=_variants(first, visual="字" * 513))
    before = await _counts(e["session_factory"])
    res = await c.post(BASE + "/preview", json=body)
    assert res.status_code in (409, 422), res.text
    assert before == await _counts(e["session_factory"])


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_kind", ["external_suffix", "traversal", "missing_file", "sha_mismatch"])
async def test_review3_relative_output_dir_still_rejects_invalid_records(exp_env, monkeypatch, bad_kind):
    e = exp_env
    root = e["output_dir"].resolve()
    monkeypatch.chdir(root.parent)
    monkeypatch.setattr(get_settings(), "output_dir", Path(root.name))
    expected_sha = _sha(e["files"]["cut"])
    if bad_kind == "external_suffix":
        other = root.parent / "external_other" / root.name / "P"
        other.mkdir(parents=True, exist_ok=True)
        fp = other / "cut.mp4"
        fp.write_bytes(e["files"]["cut"].read_bytes())
        vpath = str(fp)
        expected_reason = "external_root_path"
    elif bad_kind == "traversal":
        vpath = f"{root.name}/../external_other/{root.name}/P/cut.mp4"
        expected_reason = "external_root_path"
    elif bad_kind == "missing_file":
        e["files"]["cut"].unlink()
        vpath = str(Path(root.name) / "P" / "cut.mp4")
        expected_reason = "missing_file"
    else:
        vpath = str(Path(root.name) / "P" / "cut.mp4")
        expected_sha = "0" * 64
        expected_reason = "sha256_mismatch"
    async with e["session_factory"]() as db:
        db.add(SceneBranchEvent(
            workspace_id="default", project_id="P", branch_id=e["branch_id"], revision=e["revision"],
            actor="tester", action="choose", request_id=f"choose-r3-{bad_kind}", request_hash="b" * 64,
            details={"name": "R", "final": {"asset_id": "FINAL", "sha256": expected_sha}},
        ))
        db.add(VideoRecord(id=f"BAD_{bad_kind}", title="坏路径", video_path=vpath))
        proj = await db.get(WebProject, "P")
        proj.last_video_id = f"BAD_{bad_kind}"
        await db.flush()
        audit = await build_ownership_audit(db)
        assert audit["summary"]["studio_matched_video_records"] == 0
        assert audit["summary"]["studio_adopted_without_video_record"] == 1
        assert audit["studio_without_video_record"][0]["reason"] == expected_reason
