"""Exercise the local bridge through real session, media, graph and grant gates."""
import base64
import hashlib
import json
import subprocess

import numpy as np
import pytest
import soundfile as sf
from sqlalchemy import select

from config.settings import get_settings
from db.models import ConversationState, DeliveryVersion, WebAsset, WebProject
from services.generation import graph
from services.merchant import canvas_tracks
from tests import test_merchant_canvas as base
from tests.test_merchant_canvas import ROOT, _manual, _proof, _upload, desk, env, web_env  # noqa: F401


def movie(path, frames, audio=False, split=False):
    source = "color=c=gray:s=90x160:r=30"
    if split:
        source += ",drawbox=color=orange:t=fill:enable='gte(n,11)'"
    sound = ["-f", "lavfi", "-i", "anullsrc=cl=stereo:r=48000:d=1", "-c:a", "aac"] if audio else []
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i",
                    source, *sound, "-frames:v", str(frames), "-pix_fmt", "yuv420p",
                    "-c:v", "libx264", str(path)], check=True)
    return path.read_bytes()


async def _linked(desk, env, tmp_path, monkeypatch, audio=False, split=False):
    pid = "FILE-1"
    monkeypatch.setattr(base, "JOB", pid)
    monkeypatch.setattr(get_settings(), "output_dir", tmp_path)
    path, target = await _manual(desk)
    raw = movie(tmp_path / "final.mp4", 30, audio, split)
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
    return path, target, first, project, file


@pytest.mark.asyncio
async def test_local_shots_require_a_registered_matching_master_and_preserve_history(desk, env, tmp_path, monkeypatch):
    path, target, first, project, file = await _linked(desk, env, tmp_path, monkeypatch)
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


@pytest.mark.asyncio
async def test_local_dialogue_audition_and_versioned_audio(desk, env, tmp_path, monkeypatch):
    path, target, first, project, _ = await _linked(desk, env, tmp_path, monkeypatch, audio=True)
    before = await desk.get(project)
    movie(tmp_path / "plate.mp4", 30)
    for stem in ("voice.wav", "bed.wav"):
        sf.write(tmp_path / stem, np.zeros((48000, 2)), 48000)
    (tmp_path / "cues.json").write_text(json.dumps([dict(start_frame=0, end_frame=19, text="原字")]))
    digest = canvas_tracks.install(before, tmp_path)
    linked = await desk.get(project)
    e = linked["editor"]
    assert e["tracks_hash"] == digest and e["link_hash"] != before["editor"]["link_hash"]
    assert e["cues"]["S1"][0]["end_frame"] == e["cues"]["S2"][0]["start_frame"] == 11
    assert "voice.wav" not in str(e)
    base_url = path + "/projects/" + first["project_id"]
    body = dict(**desk.scope, expected_revision=2, brief_version=1, parent_version=1, adjustments={},
                request_id="voice-001", link_hash=e["link_hash"], dialogue={"S2": dict(captions={"C1": "改字"}, gain_db=1)})

    async def post(status, suffix="/refine", **changes):
        r = await desk.client.post(base_url + suffix, json={**body, **changes}, headers=desk.headers)
        assert r.status_code == status, r.content[:180]
        return r

    await post(409, link_hash=before["editor"]["link_hash"])
    await post(422, dialogue={"S1": dict(captions={"C2": "bad"})})
    await post(422, dialogue={"S2": dict(gain_db=7)})
    await post(404, "/audition/S3")
    preview = await post(200, "/audition/S2")
    assert "no-store" in preview.headers["cache-control"]
    assert preview.headers["content-type"] == "video/mp4"
    assert len((await desk.get(path + "/versions"))["versions"]) == 1
    sf.write(tmp_path / "dub.wav", np.ones(10000) * .1, 48000)
    raw = (tmp_path / "dub.wav").read_bytes()
    take = hashlib.sha256(raw).hexdigest()
    body["dialogue"]["S2"]["take"] = take
    await post(422)
    recording = dict(wav=base64.b64encode(raw).decode(), authorized=False)
    body["recordings"] = {"S2": recording}
    await post(422)
    recording["authorized"] = True
    child = (await post(201)).json()
    assert child["version"] == 2 and child["duration_ms"] == 1000
    assert child["assets"]["dub_S2"]["sha256"] == take and recording["wav"] not in str(child)
    assert child["shots"][0]["onscreen_text"] == "原字" and child["shots"][1]["onscreen_text"] == "改字"
    assert child == (await post(201)).json()
    follow = await desk.get(ROOT + child["project_id"])
    base_url = path + "/projects/" + child["project_id"]
    body.update(link_hash=follow["editor"]["link_hash"], parent_version=2, request_id="voice-002",
                recordings={}, dialogue=follow["editor"]["dialogue"])
    body["dialogue"]["S2"]["gain_db"] = -1
    third = (await post(201)).json()
    assert third["assets"]["dub_S2"]["sha256"] == take
    await desk.send(path + "/grants/" + target["grant_id"] + "/revoke", 2, purposes=["production"], reason="撤销")
    await desk.get(ROOT + child["project_id"] + "/media/" + child["assets"]["dub_S2"]["id"], 404)
    await post(404)


def test_gain_and_mute_leave_bed_and_other_shots_untouched(tmp_path):
    samples = np.full((48000, 2), 0.125)
    sf.write(tmp_path / "voice.wav", samples, 48000)
    sf.write(tmp_path / "bed.wav", samples / 2, 48000)
    shots = [dict(shot_id="S1", start_frame=0, end_frame=11), dict(shot_id="S2", start_frame=11, end_frame=30)]
    for change, gain in [(dict(gain_db=1), 10**.05), (dict(mute=True), 0)]:
        canvas_tracks.mix({}, shots, {"S2": canvas_tracks.Dialogue(**change)}, {}, tmp_path)
        data, rate = sf.read(tmp_path / "mix.wav")
        assert rate == 48000 and data.shape == samples.shape
        assert np.allclose(data[:17600], .1875)
        assert np.allclose(data[17700:-100], .0625 + .125*gain)


async def _layers(desk, env, tmp_path, monkeypatch):
    from services.merchant import canvas_pictures

    path, target, first, project, _ = await _linked(desk, env, tmp_path, monkeypatch, audio=True, split=True)
    movie(tmp_path / "plate.mp4", 30, split=True)
    for stem in ("voice.wav", "bed.wav"):
        sf.write(tmp_path / stem, np.zeros((48000, 2)), 48000)
    (tmp_path / "cues.json").write_text(json.dumps([dict(start_frame=0, end_frame=19, text="原字")]))
    canvas_tracks.install(await desk.get(project), tmp_path)
    before = await desk.get(project)
    movie(tmp_path / "background.mp4", 30, split=True)
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                    "color=black@0:s=90x160:r=30,format=argb", "-frames:v", "30",
                    "-c:v", "qtrle", str(tmp_path / "titles.mov")], check=True)
    (tmp_path / "marks.mov").write_bytes((tmp_path / "titles.mov").read_bytes())
    with pytest.raises(ValueError):
        canvas_pictures.install(before, tmp_path, {"not-in-order": "a" * 64})
    digest = canvas_pictures.install(before, tmp_path, {})
    e = (await desk.get(project))["editor"]
    assert e["pictures_hash"] == digest and e["photo_shots"] == []
    return path, target, first, before, e


@pytest.mark.asyncio
async def test_picture_candidates_and_replacement_history(desk, env, tmp_path, monkeypatch):
    from PIL import Image

    path, target, first, before, e = await _layers(desk, env, tmp_path, monkeypatch)
    base_url = path + "/projects/" + first["project_id"]
    pic = dict(source="original", motion="push", zoom=104, amount=6, x=0, y=0, start_ms=0, digest="")
    body = dict(**desk.scope, expected_revision=2, brief_version=1, parent_version=1, adjustments={},
                request_id="picture-01", link_hash=e["link_hash"], pictures={"S2": pic},
                dialogue={"S2": dict(captions={"C1": "新字"}, gain_db=1)})

    async def post(status, suffix="/refine", **changes):
        r = await desk.client.post(base_url + suffix, json={**body, **changes}, headers=desk.headers)
        assert r.status_code == status, r.content[:180]
        return r

    await post(409, link_hash=before["editor"]["link_hash"])
    await post(422, pictures={"S9": pic})
    await post(422, pictures={"S1": dict(pic, source="photo")})
    await post(422, pictures={"S1": dict(pic, amount=0)})
    data = movie(tmp_path / "take.mp4", 30, audio=True)
    video = dict(pic, source="video", motion="right", digest=hashlib.sha256(data).hexdigest())
    media = {"S2": dict(data=base64.b64encode(data).decode(), authorized=True)}
    await post(422, "/audition/S2", pictures={"S2": dict(video, start_ms=500)}, media=media)
    await post(200, "/audition/S2", pictures={"S2": video}, media=media)
    preview = await post(200, "/audition/S2")
    assert "no-store" in preview.headers["cache-control"]
    assert len((await desk.get(path + "/versions"))["versions"]) == 1
    Image.new("RGB", (720, 90), "red").save(tmp_path / "still.jpg")
    raw = (tmp_path / "still.jpg").read_bytes()
    imported = dict(pic, source="image", motion="still", amount=0, digest="a" * 64)
    body["pictures"]["S1"] = imported
    await post(422)
    upload = dict(data=base64.b64encode(raw).decode(), authorized=False)
    body["media"] = {"S1": upload}
    await post(422)
    upload["authorized"] = True
    await post(422)
    imported["digest"] = hashlib.sha256(raw).hexdigest()
    child = (await post(201)).json()
    assert child == (await post(201)).json()
    assert child["duration_ms"] == 1000 and child["version"] == 2
    assert child["shots"][1]["onscreen_text"] == "新字"
    assert child["shots"][0]["clip"] == "picture_S1" and upload["data"] not in str(child)
    e = (await desk.get(ROOT + child["project_id"]))["editor"]
    base_url = path + "/projects/" + child["project_id"]
    body.update(link_hash=e["link_hash"], parent_version=2, request_id="picture-02", media={})
    body.pop("pictures")
    await post(409)
    await post(422, pictures={"S1": dict(imported, zoom=109)})
    monkeypatch.setattr(canvas_tracks, "mix", lambda *args: pytest.fail("picture-only changes must reuse audio"))
    third = (await post(201, pictures={"S1": imported})).json()
    assert third["assets"]["picture_S1"]["sha256"] == child["assets"]["picture_S1"]["sha256"]
    assert "picture_S2" not in third["assets"]
    await desk.send(path + "/grants/" + target["grant_id"] + "/revoke", 2, purposes=["production"], reason="撤销")
    await desk.get(ROOT + child["project_id"] + "/media/" + child["assets"]["picture_S1"]["id"], 404)
    await post(409, "/audition/S1")


@pytest.mark.asyncio
async def test_recuts_keep_the_dialogue_clock_and_can_be_reedited(desk, env, tmp_path, monkeypatch):
    path, _, first, _, e = await _layers(desk, env, tmp_path, monkeypatch)
    url = path + "/projects/" + first["project_id"]
    first_cut = dict(shot_id="S1", origin_id="S1", frames=11)
    second = dict(shot_id="S2", origin_id="S2", frames=19)
    added = dict(shot_id="S3", origin_id="S1", frames=8)
    body = dict(**desk.scope, expected_revision=2, brief_version=1, parent_version=1, adjustments={},
                request_id="recut-001", link_hash=e["link_hash"],
                dialogue={"S2": dict(captions={"C1": "新字"}, gain_db=1)})

    async def post(status, seq, suffix="/refine", **changes):
        r = await desk.client.post(url + suffix, json={**body, "sequence": seq, **changes}, headers=desk.headers)
        assert r.status_code == status, r.content[:160]
        return r

    for invalid in ([], [first_cut, first_cut], [dict(added, origin_id="S9")],
                    [dict(second, frames=0)], [dict(first_cut, origin_id="S2")]):
        await post(422, invalid)
    seq = [dict(second, frames=14), added, dict(first_cut, frames=8)]
    preview = await post(200, seq, "/audition/all")
    assert "no-store" in preview.headers["cache-control"]
    assert len((await desk.get(path + "/versions"))["versions"]) == 1
    child = (await post(201, seq)).json()
    assert child == (await post(201, seq)).json()
    assert child["duration_ms"] == 1000
    assert [(s["shot_id"], s["start_frame"], s["end_frame"]) for s in child["shots"]] == [
        ("S2", 0, 14), ("S3", 14, 22), ("S1", 22, 30)]
    assert child["shots"][0]["onscreen_text"] == "原字\n新字"
    assert child["shots"][1]["caption_cues"][0]["end_frame"] == 19
    assert child["timeline"][-1]["end_ms"] == 1000
    cur = (await desk.get(ROOT + child["project_id"]))["editor"]
    assert cur["master_shots"] == e["shots"] and cur["editable"]
    url = path + "/projects/" + child["project_id"]
    body.update(link_hash=cur["link_hash"], parent_version=2, request_id="recut-002")
    shorter = [dict(added, frames=17)]
    await post(200, shorter, "/audition/S3")
    third = (await post(201, shorter)).json()
    assert third["duration_ms"] == 567 and len(third["shots"]) == 1
    assert third["shots"][0]["origin_id"] == "S1"
    cur = (await desk.get(ROOT + third["project_id"]))["editor"]
    url = path + "/projects/" + third["project_id"]
    body.update(link_hash=cur["link_hash"], parent_version=3, request_id="recut-003")
    await post(200, [first_cut, second, added], "/audition/all")
    assert not (await desk.get(ROOT + child["project_id"]))["editor"]["editable"]


def test_caption_crossing_old_cut_merges_only_when_text_matches():
    from services.merchant.canvas_sequence import cues

    sheet = dict(master_shots=[dict(shot_id=sid) for sid in ("S1", "S2")], shots=[], cues={
        "S1": [dict(id="C1", start_frame=4, end_frame=11, text="原字", crossing=True)],
        "S2": [dict(id="C1", start_frame=11, end_frame=19, text="原字", crossing=True)],
    })
    shot = dict(start_frame=0, end_frame=14)
    assert cues(sheet, shot, {}) == [dict(id="C1", start_frame=4, end_frame=14, text="原字", crossing=True)]
    edited = cues(sheet, shot, {"S2": dict(captions={"C1": "新字"})})
    assert [c["text"] for c in edited] == ["原字", "新字"]


@pytest.mark.asyncio
async def test_transition_previews_history_and_removal(desk, env, tmp_path, monkeypatch):
    path, _, first, _, editor = await _layers(desk, env, tmp_path, monkeypatch)
    url = path + "/projects/" + first["project_id"]
    first_cut = dict(shot_id="S1", origin_id="S1", frames=11)
    second = dict(shot_id="S2", origin_id="S2", frames=19)
    dissolve = dict(effect="fade", frames=6)
    body = dict(**desk.scope, expected_revision=2, brief_version=1, parent_version=1, adjustments={},
                request_id="transition-01", link_hash=editor["link_hash"])

    async def post(status, seq, suffix="/refine"):
        r = await desk.client.post(url + suffix, json={**body, "sequence": seq}, headers=desk.headers)
        assert r.status_code == status, r.content[:160]
        return r

    for invalid in [dict(dissolve, frames=0), dict(dissolve, frames=12), dict(dissolve, effect="invalid")]:
        await post(422, [dict(first_cut, transition=invalid), second])
    await post(422, [first_cut, dict(second, transition=dissolve)])
    seq = [dict(first_cut, transition=dissolve), second]
    await post(404, seq, "/audition/join-S2")
    preview = await post(200, seq, "/audition/join-S1")
    assert "no-store" in preview.headers["cache-control"]
    assert len((await desk.get(path + "/versions"))["versions"]) == 1
    child = (await post(201, seq)).json()
    assert child == (await post(201, seq)).json()
    assert child["duration_ms"] == 1000 and child["shots"][0]["transition"] == dissolve
    assert child["shots"][1]["start_frame"] == 11
    editor = (await desk.get(ROOT + child["project_id"]))["editor"]
    assert editor["shots"][0]["transition"] == dissolve and "transition" not in editor["master_shots"][0]
    url = path + "/projects/" + child["project_id"]
    body.update(link_hash=editor["link_hash"], parent_version=2, request_id="transition-02")
    await post(422, seq)
    restored = (await post(201, [first_cut, second])).json()
    assert "transition" not in restored["shots"][0] and restored["timeline"] == child["timeline"]


@pytest.mark.parametrize("effect", ["fade", "fadeblack", "wipeleft", "wiperight", "slideleft", "circleopen"])
def test_adjacent_transitions_keep_both_clocks(effect):
    from services.merchant import canvas_sequence

    graph, shots, inputs = [], [], {}
    for i, color in enumerate(("black", "white", "black")):
        sid = f"S{i+1}"
        shot = dict(shot_id=sid, start_frame=i*30, end_frame=(i+1)*30)
        if i < 2:
            shot["transition"] = dict(effect=effect, frames=(6, 9)[i])
        shots.append(shot)
        inputs[sid] = f"[{sid}]"
        graph.append(f"color={color}:size=90x160:rate=30:d=1,format=yuv420p[{sid}]")
    canvas_sequence.transitions(graph, shots, inputs, 30)
    graph.append("".join(inputs.values()) + "concat=n=3:v=1:a=0[out]")
    raw = subprocess.check_output(["ffmpeg", "-v", "error", "-filter_complex_threads", "2",
                                   "-filter_complex", ";".join(graph), "-map", "[out]",
                                   "-pix_fmt", "yuv420p", "-f", "rawvideo", "-"])
    y = np.frombuffer(raw, dtype=np.uint8).reshape(90, 240, 90)[:, :160].mean(axis=(1, 2))
    assert y[0] < 20 and y[40] > 230 and y[-1] < 20
    if effect == "fadeblack":
        assert min(y[56:65]) < 25
    else:
        assert 20 < y[30] < 230 and 20 < y[60] < 230
    if effect == "fade":
        # Exact affected frames around the two cuts, with no lost or duplicated frames.
        assert np.where((y > 20) & (y < 230))[0].tolist() == [*range(27, 33), *range(56, 65)]
        assert np.all(np.diff(y[26:34]) > 0) and np.all(np.diff(y[55:66]) < 0)


def test_music_and_effects_use_separate_clocks(tmp_path):
    samples = np.full((48000, 2), .125)
    sf.write(tmp_path / "voice.wav", samples, 48000)
    sf.write(tmp_path / "bed.wav", samples, 48000)
    sf.write(tmp_path / "music.wav", samples / 2, 48000)
    sf.write(tmp_path / "effect.wav", samples[:, 0], 48000)
    data = (tmp_path / "effect.wav").read_bytes()
    fx = canvas_tracks.Effect(take=hashlib.sha256(data).hexdigest(), gain_db=-6, offset_frames=2)
    uploads = {"fx_S1": canvas_tracks.Recording(wav=base64.b64encode(data).decode(), authorized=True)}
    master = [dict(shot_id="S1", start_frame=0, end_frame=30)]
    cuts = [dict(shot_id="S2", start_frame=0, end_frame=27), dict(shot_id="S1", start_frame=27, end_frame=33)]
    for mute in [False, True]:
        sound = canvas_tracks.Soundtrack(music_db=-3, mute_music=mute, effects={"S1": fx})
        canvas_tracks.mix({}, master, {}, uploads, tmp_path, sound, cuts)
        mixed, _ = sf.read(tmp_path / "mix.wav")
        assert mixed.shape == (33*1600, 2)
        base = .125 + .0625 + (0 if mute else .0625 * 10**(-3/20))
        assert np.allclose(mixed[:29*1600], base)
        assert np.allclose(mixed[29*1600+144:48000], base + .125 * 10**(-6/20))
        assert np.allclose(mixed[48000:-144], .125 * 10**(-6/20))
        assert np.allclose(mixed[-1], 0)


@pytest.mark.asyncio
async def test_soundtrack_preview_reorder_and_history(desk, env, tmp_path, monkeypatch):
    path, _, first, _, editor = await _layers(desk, env, tmp_path, monkeypatch)
    url = path + "/projects/" + first["project_id"]
    body = dict(**desk.scope, expected_revision=2, brief_version=1, parent_version=1, adjustments={},
                request_id="sound-001", link_hash=editor["link_hash"])

    async def post(status, suffix="/refine", **changes):
        r = await desk.client.post(url + suffix, json={**body, **changes}, headers=desk.headers)
        assert r.status_code == status, r.content[:180]
        return r

    await post(422, soundtrack={"music_db": -3})
    master = await desk.get(ROOT + first["project_id"])
    music = tmp_path / "music.wav"
    sf.write(music, np.zeros((47999, 2)), 48000)
    with pytest.raises(ValueError):
        canvas_tracks.install_music(master, music)
    sf.write(music, np.full((48000, 2), .02), 48000)
    music_hash = canvas_tracks.install_music(master, music)
    editor = (await desk.get(ROOT + first["project_id"]))["editor"]
    assert editor["music_hash"] == music_hash
    body["link_hash"] = editor["link_hash"]
    sf.write(tmp_path / "shot.wav", np.full(30000, .1), 48000)
    data = (tmp_path / "shot.wav").read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    fx = dict(take=digest, offset_frames=2)
    body["soundtrack"] = dict(music_db=-3, effects={"S1": fx})
    await post(422)
    upload = dict(wav=base64.b64encode(data).decode(), authorized=False)
    body["recordings"] = {"fx_S1": upload}
    await post(422)
    upload["authorized"] = True
    await post(422, soundtrack=dict(effects={"S1": dict(fx, offset_frames=11)}))
    await post(422, soundtrack=dict(effects={"S1": dict(fx, take="a"*64)}))
    await post(200, "/audition/S1")
    preview = await post(200, "/audition/all")
    child = (await post(201)).json()
    assert child["media_sha256"] == hashlib.sha256(preview.content).hexdigest()
    assert child["assets"]["fx_S1"]["sha256"] == digest
    assert upload["wav"] not in str(child)
    assert child == (await post(201)).json()
    cur = (await desk.get(ROOT + child["project_id"]))["editor"]
    url = path + "/projects/" + child["project_id"]
    body.update(link_hash=cur["link_hash"], parent_version=2, request_id="sound-002", recordings={})
    body.pop("soundtrack")
    await post(409)
    body["soundtrack"] = cur["soundtrack"]
    moved = (await post(201, sequence=[dict(shot_id=s, origin_id=s, frames=n)
                                       for s, n in [("S2", 19), ("S1", 11)]])).json()
    assert moved["assets"]["fx_S1"]["sha256"] == digest
    url = path + "/projects/" + moved["project_id"]
    cur = (await desk.get(ROOT + moved["project_id"]))["editor"]
    body.update(link_hash=cur["link_hash"], parent_version=3, request_id="sound-003")
    removed = (await post(201, soundtrack=dict(mute_music=True))).json()
    assert "fx_S1" not in removed["assets"]


@pytest.mark.parametrize("preset", ["white", "warm", "box"])
def test_caption_label_fits_edges_and_respects_size(preset):
    def label(size, x=50, y=75, text="热水"):
        style = canvas_tracks.CaptionStyle(preset=preset, size=size, x=x, y=y)
        return canvas_tracks._styled_label(text, style, 1080, 1920)

    small, _, _ = label(100)
    large, x, y = label(110, y=70)
    assert large.width > small.width
    assert abs(x + large.width/2 - 540) <= 1 and abs(y + large.height/2 - 1344) <= 1
    pixels = np.asarray(large)
    if preset == "box":
        assert (pixels[:, :, 3] == 168).any()
    elif preset == "warm":
        assert (pixels[:, :, 0].astype(int) - pixels[:, :, 2] > 120).any()
    for edge in (0, 100):
        image, x, y = label(200, edge, edge, "长字幕" * 10)
        assert 0 <= x <= 1080-image.width and 0 <= y <= 1920-image.height


@pytest.mark.asyncio
async def test_caption_style_stops_at_current_cut_and_survives_reopen(desk, env, tmp_path, monkeypatch):
    path, _, first, _, editor = await _layers(desk, env, tmp_path, monkeypatch)
    url = path + "/projects/" + first["project_id"]
    body = dict(**desk.scope, expected_revision=2, brief_version=1, parent_version=1,
                adjustments={}, request_id="styling-01", link_hash=editor["link_hash"])

    async def post(status, suffix="/refine", **changes):
        r = await desk.client.post(url + suffix, json={**body, **changes}, headers=desk.headers)
        assert r.status_code == status, r.content[:160]
        return r

    style = dict(preset="warm", size=160, x=50, y=20)
    await post(422, caption_styles={"S9": style})
    await post(422, caption_styles={"S1": dict(style, size=0)})
    await post(422, caption_styles={"S1": dict(style, preset="other")})
    body["caption_styles"] = {"S1": style}
    await post(200, "/audition/S1")
    # The first caption crosses the old cut at 11 and the new cut at 14.
    body["sequence"] = [dict(shot_id=sid, origin_id=sid, frames=n) for sid, n in (("S1", 14), ("S2", 16))]
    preview = await post(200, "/audition/all")
    raw = subprocess.check_output(["ffmpeg", "-v", "error", "-i", "pipe:0", "-f", "rawvideo",
                                   "-pix_fmt", "rgb24", "-"], input=preview.content)
    frames = np.frombuffer(raw, dtype=np.uint8).reshape(30, 160, 90, 3)
    # The first shot is grey, the second orange. Only the label has a dark outline.
    dark = frames[:, 18:46, :, 0].min(axis=(1, 2)) < 85
    assert dark[:14].all() and not dark[14:].any()
    child = (await post(201)).json()
    assert child == (await post(201)).json()
    assert child["shots"][0]["onscreen_text"] == child["shots"][1]["onscreen_text"] == "原字"
    cur = (await desk.get(ROOT + child["project_id"]))["editor"]
    assert cur["caption_styles"] == {"S1": style} and cur["dialogue"] == {}
    url = path + "/projects/" + child["project_id"]
    body.update(link_hash=cur["link_hash"], parent_version=2, request_id="styling-02")
    body.pop("caption_styles")
    await post(409)
    restored = (await post(201, caption_styles={})).json()
    assert "caption_styles" not in (await desk.get(ROOT + restored["project_id"]))["editor"]


def test_trim_across_recut_preserves_baked_neighbour():
    shots = [dict(shot_id="S2", start_frame=11, end_frame=30)]
    sheet = dict(shots=[dict(shot_id="S1", start_frame=0, end_frame=14),
                        dict(shot_id="S2", start_frame=14, end_frame=30)],
                 cues={"S2": [dict(id="C1", start_frame=11, end_frame=19, text="原字")]},
                 caption_times={"S2.C1": [[11, 14], [16, 18]]})
    assert list(canvas_tracks.caption_changes(shots, sheet, {}, (11, 14))) == []
    assert list(canvas_tracks.caption_changes(shots, sheet, {}, (14, 30))) == [
        (canvas_tracks._window(14, 16, 14), ""), (canvas_tracks._window(18, 19, 14), "")]


@pytest.mark.asyncio
async def test_caption_timing_preview_save_reopen_and_reset(desk, env, tmp_path, monkeypatch):
    path, _, first, _, editor = await _layers(desk, env, tmp_path, monkeypatch)
    url = path + "/projects/" + first["project_id"]
    body = dict(**desk.scope, expected_revision=2, brief_version=1, parent_version=1,
                adjustments={}, request_id="timing-01", link_hash=editor["link_hash"])

    async def post(status, suffix="/refine", **changes):
        r = await desk.client.post(url + suffix, json={**body, **changes}, headers=desk.headers)
        assert r.status_code == status, r.content[:160]
        return r

    await post(422, caption_times={"S1.C2": [[1, 3]]})
    for invalid in ([], [[2]], [[2, 2]], [[5, 3]], [[1, 12]], [[1, 4], [3, 8]]):
        await post(422, caption_times={"S1.C1": invalid})
    body["caption_times"] = {"S1.C1": [[3, 9]], "S2.C1": [[13, 23]]}
    await post(200, "/audition/S2")
    body["caption_styles"] = {"S1": dict(preset="warm", size=160, x=50, y=20)}
    preview = await post(200, "/audition/all")
    raw = subprocess.check_output(["ffmpeg", "-v", "error", "-i", "pipe:0", "-f", "rawvideo",
                                   "-pix_fmt", "rgb24", "-"], input=preview.content)
    frames = np.frombuffer(raw, dtype=np.uint8).reshape(30, 160, 90, 3)
    assert np.where(frames[:, 18:46, :, 0].min(axis=(1, 2)) < 85)[0].tolist() == list(range(3, 9))
    child = (await post(201)).json()
    assert child == (await post(201)).json()
    assert [(c["start_frame"], c["end_frame"]) for shot in child["shots"]
            for c in shot["caption_cues"]] == [(3, 9), (13, 23)]
    cur = (await desk.get(ROOT + child["project_id"]))["editor"]
    assert cur["caption_times"] == body.pop("caption_times") and cur["cues"] == editor["cues"]
    url = path + "/projects/" + child["project_id"]
    body.update(link_hash=cur["link_hash"], parent_version=2, request_id="timing-02")
    await post(409)
    restored = (await post(201, caption_times={})).json()
    assert "caption_times" not in (await desk.get(ROOT + restored["project_id"]))["editor"]
