"""C06/C07: private imported evidence survives reopening and legacy workbench calls."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from config.settings import get_settings
from db.models import (
    ConversationState, GraphNode, GraphVersion, SceneBranch, SceneOrder, UsageCharge,
    WebAsset, WebProject, WebProjectEvent,
)
from services.generation import graph_store, web_notifier
from services.merchant import canvas_projection as projection
from tests.test_web_api import web_env  # noqa: F401


PID = "MC1234567890ABCD"
CID = projection.conversation_id(PID)
API = "/api/v1/web"
URL = f"{API}/projects/{PID}"


def _payload(whole=False):
    snapshot = {
        "job_id": "web-job-with-a-long-source-identifier",
        "fingerprint": "a" * 64, "mode": "whole" if whole else "shots",
        "variant": "branded", "final": "final", "duration_ms": 6000, "voice_key": "test",
        "has_audio": True, "has_card": True, "has_brand": True,
        "timeline": [{"kind": "brand", "start_ms": 0, "end_ms": 6000}],
        "shots": [
            {"shot_id": "S3", "index": 5, "type": "hero", "role": "商品", "scene_summary": "这款咖啡的近景",
             "narration": "第一杯", "onscreen_text": "周末 16.90 元",
             "word_timestamps": [{"word": "杯", "start_ms": 1000}],
             "duration_ms": 3500, "freeze_ms": 500, "frame": "S3.frame", "clip": "S3.clip",
             "frame_role": "first_frame", "clip_method": "image_to_video",
             "source_status": {"frame": "verified", "clip": "verified"},
             "audio": "S3.audio", "missing": []},
            {"shot_id": "S7", "index": 8, "type": "end", "duration_ms": 2500,
             "narration": None, "missing": ["frame", "clip", "audio"]},
        ],
    }
    ids = {"final": "VIDEO"}
    if not whole:
        ids.update({"S3.frame": "FRAME", "S3.clip": "CLIP", "S3.audio": "VOICE"})
    return projection.build_payload(snapshot, ids, order_id="ORDER", version=2, source_id="SOURCE")


async def _seed(env, *, whole=False, commit=True):
    payload = _payload(whole)
    async with env["session_factory"]() as db:
        owner = WebProject(id=PID, conversation_id=CID, status="completed")
        db.add(owner)
        db.add(WebProject(id="ABC", conversation_id="web:ABC"))
        db.add(WebProject(id="OTHER", conversation_id="commercial:OTHER", workspace_id="other"))
        db.add(ConversationState(conversation_id=CID, payload=payload))
        await db.flush()
        for key, aid in payload["commercial_source"]["asset_ids"].items():
            db.add(WebAsset(id=aid, project_id=PID, rel_path=f"merchant-canvas/ws/frozen/{key}"))
        await projection.project_graph(db, owner, payload)
        if commit:
            await db.commit()
        else:
            await db.rollback()
    return payload


@pytest.mark.asyncio
@pytest.mark.parametrize("whole", [False, True])
async def test_commercial_review_survives_reopen_and_graph_backfill(web_env, whole):
    expected = await _seed(web_env, whole=whole)
    # A late old writer, or a re-run of the graph projection, must use the imported review.
    await graph_store.sync(PID, review={}, committed={"enriched_clips": [{"clip_no": 4}]})
    async with web_env["session_factory"]() as db:
        payload = (await db.get(ConversationState, CID)).payload
        assert payload == expected
        review = payload["completed_review"]
        assert review["final_asset_id"] == "VIDEO" and review["final_version"] == 2
        source = payload["commercial_source"]
        assert source["order_id"] == "ORDER" and source["source_id"] == "SOURCE"
        assert source["job_id"] == "web-job-with-a-long-source-identifier"
        nodes, versions, _ = await graph_store._rows(db, await db.get(WebProject, PID))
        active = {node.key: node.current_version_id for node in nodes if node.active}
        media = {v.id: v.inputs["asset_id"] for v in versions if v.inputs.get("asset_id")}
        assert all(v.file_ref is None and v.cost_cny is None for v in versions)
        assert media[active["final"]] == "VIDEO"
        if whole:
            assert set(active) == {"final"}
            assert review["enriched_clips"] == [] and review["composed_from"] == {}
            assert review["narration_text"] == ""
            return
        first, missing = review["enriched_clips"]
        assert first["shot_id"] == "S3" and first["original_index"] == 5
        assert first["freeze_ms"] == 500 and first["duration_sec"] == 3.5
        assert first["onscreen_text"] == "周末 16.90 元"
        assert review["narration_text"] == "第一杯" and review["voice_key"] == "test"
        assert first["word_timestamps"][0]["start_ms"] == 1000
        assert first["audio_asset_id"] == "VOICE"
        shot_version = next(v for v in versions if v.id == active["shot:0"])
        assert shot_version.inputs["audio_asset_id"] == "VOICE"
        assert shot_version.upstream["frame:0"] == "#1" and shot_version.upstream["script:0"]
        assert first["versions"][0]["asset_id"] == media[active["shot:0"]] == "CLIP"
        assert first["current_version"] == first["frame_pick"] == 1
        assert first["first_frame_asset_id"] == media[active["frame:0"]] == "FRAME"
        assert missing["current_version"] is None and not missing["versions"]
        assert not missing["frame_options"] and active["shot:1"] is None
        assert review["composed_from"] == {"1": 1}


@pytest.mark.asyncio
async def test_commercial_projection_is_atomic(web_env):
    await _seed(web_env, commit=False)
    async with web_env["session_factory"]() as db:
        for model in (WebProject, ConversationState, WebAsset, GraphNode, GraphVersion):
            assert not (await db.execute(select(model))).first()


@pytest.mark.asyncio
async def test_ordinary_project_read_write_media_and_old_engine_isolation(web_env, monkeypatch):
    for field in ("scene_graph_workspaces", "scene_studio_workspaces", "experiment_workspaces"):
        monkeypatch.setattr(get_settings(), field, "default")
    payload = await _seed(web_env)
    client = web_env["client"]
    # An unrelated file with the same relative path must never be served by the public media handler.
    alias = web_env["output_dir"] / "merchant-canvas/ws/frozen/final"
    alias.parent.mkdir(parents=True)
    alias.write_bytes(b"unrelated file")
    projects = (await client.get(f"{API}/projects?limit=1")).json()["items"]
    assert [p["id"] for p in projects] == ["ABC"]
    assert (await client.get(f"{API}/projects/ABC")).status_code == 200
    assert (await client.get(f"{API}/projects/OTHER")).status_code == 404
    assert (await client.get(f"{API}/assets/VIDEO?download=1")).status_code == 404
    for method, path, body in [
        ("GET", "", None), ("GET", "/estimate", None), ("GET", "/refresh-plan", None),
        ("PATCH", "/shots/0/script", {"narration": "改写原稿"}),
        ("POST", "/refresh", {"plan_id": "blocked"}),
        ("POST", "/finals", {"plan_id": "blocked", "shots": [1]}),
        ("POST", "/recompose", None), ("POST", "/resume", None), ("POST", "/generate", None),
    ]:
        response = await client.request(method, URL + path, json=body)
        assert response.status_code == 409 and "商家工单" in response.text, (path, response.text)
    for path in ("/studio", "/branches", "/experiments", "/experiments/options"):
        assert (await client.get(f"{API}/projects/ABC{path}")).status_code == 200, path
        resp = await client.get(URL + path)
        assert resp.status_code == 404 and "项目不存在" in resp.text, path
    resp = await client.post(URL + "/branches", json={"request_id": "blocked"})
    assert resp.status_code == 404 and "项目不存在" in resp.text
    resp = await client.post(URL + "/branches/old/lifecycle", json={
        "request_id": "blocked", "revision": 1, "meta_version": 1, "action": "choose",
    })
    assert resp.status_code == 404 and "项目不存在" in resp.text
    store = web_env["store"]
    with pytest.raises(ValueError, match="商家工单"):
        await store.save(CID, completed_review={})
    with pytest.raises(ValueError, match="商家工单"):
        await store.pop_keys(CID, "commercial_source")
    with pytest.raises(ValueError, match="商家工单"):
        await store.delete(CID)
    assert (await store.get(CID)).payload == payload
    assert await web_notifier.update_project_fields(PID, status="generating") is None
    assert await web_notifier.register_project_asset(PID, alias, title="changed") is None
    assert not await web_notifier.append_project_event(PID, "update", {"changed": True})
    async with web_env["session_factory"]() as db:
        assert (await db.get(WebProject, PID)).status == "completed"
        assert (await db.get(WebAsset, "VIDEO")).title == ""
        for model in (SceneBranch, SceneOrder, UsageCharge, WebProjectEvent):
            assert not (await db.execute(select(model))).first()


def test_private_media_cannot_be_re_registered_from_nested_output_root(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "output_dir", tmp_path)
    monkeypatch.setattr(get_settings(), "data_dir", tmp_path / "data")
    protected = tmp_path / "data/merchant-canvas/x"
    protected.mkdir(parents=True)
    (tmp_path / "alias").symlink_to(protected)
    for path in ("data/merchant-canvas/x/final", "alias/final"):
        with pytest.raises(ValueError):
            web_notifier.resolve_output_relative_path(tmp_path / path)
        with pytest.raises(ValueError):
            web_notifier.resolve_safe_asset_path(path)
