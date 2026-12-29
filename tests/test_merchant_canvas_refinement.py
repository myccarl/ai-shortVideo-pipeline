"""Exercise the local bridge through real session, media, graph and grant gates."""
import hashlib
import subprocess

import pytest
from sqlalchemy import select

from config.settings import get_settings
from db.models import ConversationState, DeliveryVersion, WebAsset, WebProject
from services.generation import graph
from tests import test_merchant_canvas as base
from tests.test_merchant_canvas import ROOT, _manual, _proof, _upload, desk, env, web_env  # noqa: F401


def movie(path, frames):
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i",
                    "color=c=gray:s=90x160:r=30", "-frames:v", str(frames), "-pix_fmt", "yuv420p",
                    "-c:v", "libx264", str(path)], check=True)
    return path.read_bytes()


@pytest.mark.asyncio
async def test_local_shots_require_a_registered_matching_master_and_preserve_history(desk, env, tmp_path, monkeypatch):
    pid = "FILE-1"
    monkeypatch.setattr(base, "JOB", pid)
    monkeypatch.setattr(get_settings(), "output_dir", tmp_path)
    path, target = await _manual(desk)
    raw = movie(tmp_path / "final.mp4", 30)
    first = await _upload(desk, path, target, raw, _proof(await _upload(desk, path, target, raw)))
    project = ROOT + first["project_id"]
    assert "editor" not in await desk.get(project)
    clips, media = [], {"final.mp4": hashlib.sha256(raw).hexdigest()}
    for n, length in enumerate((11, 19), 1):
        file = tmp_path / f"clip_{n:02d}_preview.mp4"
        media[file.name] = hashlib.sha256(movie(file, length)).hexdigest()
        clip = dict(clip_no=n, current_version=1, scene_summary="分镜", duration_sec=length / 30,
                    narration_segment=f"口播{n}")
        clip["versions"] = [dict(n=1, path=str(file), script=graph.script_version(clip),
                                 inputs=dict(duration_sec=length / 30))]
        clips.append(clip)
    payload = dict(last_video_id="original", last_video_path=str(tmp_path / "final.mp4"),
                   completed_review=dict(source_name="manual", final_version="original", final_stale=False,
                                         enriched_clips=clips, composed_from={"1": 1, "2": 1}),
                   local_intake=dict(scope="internal_preview", order_id=first["order_id"], media=media, sources={}))
    async with env["session_factory"]() as db:
        db.add(WebProject(id=pid, workspace_id=target["workspace_id"], conversation_id="web:"+pid,
                          last_video_id="original", status="completed"))
        db.add(ConversationState(conversation_id="web:"+pid, payload=payload))
        await db.flush()
        for name in media:
            db.add(WebAsset(project_id=pid, kind="video", mime_type="video/mp4", rel_path=name))
        await db.commit()
    linked = await desk.get(project)
    editor = linked["editor"]
    assert linked["mode"] == "whole" and editor["editable"]
    assert [s["start_ms"] for s in editor["shots"]] == [0, 367]
    assert str(tmp_path) not in str(editor)
    url = path + "/projects/" + first["project_id"] + "/refine"
    request = dict(**desk.scope, expected_revision=2, brief_version=1, parent_version=1,
                   request_id="edit-001", link_hash=editor["link_hash"], adjustments={"S2": dict(brightness=12)})

    async def save(status, **changes):
        resp = await desk.client.post(url, headers=desk.headers, json={**request, **changes})
        assert resp.status_code == status, resp.text
        return resp.json()

    await save(404, actor_id="different")
    await save(409, link_hash="0"*64)
    await save(422, adjustments={"S3": dict(zoom=101)})
    await save(422, adjustments={"S1": dict(zoom=150)})
    await save(422, adjustments={"S2": dict(path="/file")})
    await save(422, adjustments={})
    original = file.read_bytes()
    file.write_bytes(b"changed")
    assert "editor" not in await desk.get(project)
    await save(409)
    file.write_bytes(original)
    second = await save(201)
    assert second == await save(201)
    assert second["parent_version"] == 1 and second["duration_ms"] == 1000
    assert second["mode"] == "shots" and second["timeline"][1]["start_ms"] == 367
    assert second["media_sha256"] != first["media_sha256"]
    # Only the second shot gains luminance. Verify the decoded cut at frame 11, not just JSON timestamps.
    asset = second["assets"]["final"]["id"]
    response = await desk.client.get(ROOT + second["project_id"] + "/media/" + asset, headers=desk.headers)
    assert response.status_code == 200
    rendered = tmp_path / "rendered.mp4"
    rendered.write_bytes(response.content)
    samples = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(rendered), "-vf", "scale=1:1",
                                       "-f", "rawvideo", "-pix_fmt", "gray", "-"])
    assert len(samples) == 30 and max(samples[:11]) + 15 < min(samples[11:])
    await save(409, request_id="edit-002")
    assert not (await desk.get(project))["editor"]["editable"]
    assert (await desk.get(project))["media_sha256"] == first["media_sha256"]
    async with env["session_factory"]() as db:
        assert sorted((await db.execute(select(DeliveryVersion.version))).scalars()) == [1, 2]
    file.unlink()
    child = ROOT + second["project_id"]
    assert (await desk.get(child))["editor"]["adjustments"]["S2"]["brightness"] == 12
    await desk.send(path + "/grants/" + target["grant_id"] + "/revoke", 2, purposes=["production"], reason="撤销")
    await desk.get(child, 404)
    await save(404)
