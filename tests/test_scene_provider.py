import asyncio
import base64
import hashlib
import io
import json
import subprocess

import pytest
from PIL import Image

from layers.L3_visual.providers import kling3, registry
from layers.L3_visual.providers.base import ProviderPendingError, ProviderSpecError
from layers.L3_visual.providers.fake_scene import FakeSceneProvider
from layers.L3_visual.providers.kling_scene import build_scene_payload
from layers.L3_visual.providers.safe_download import UnsafeDownloadError
from layers.L3_visual.scene_contract import Shot
from scripts.scene_demo import demo, example


@pytest.fixture(autouse=True)
def no_live_provider(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("offline scene entered single-shot or paid transport")
    for module, name in [(registry, "generate_video"), (kling3, "_headers"), (kling3, "_submit_and_wait"),
                         (kling3, "build_kling30_payload")]:
        monkeypatch.setattr(module, name, forbidden)


@pytest.fixture
def sample():
    return example()


def test_capabilities_fail_closed(monkeypatch):
    monkeypatch.setattr(registry, "is_available", lambda _: True)
    caps = registry.get_capabilities("kling3").to_dict()
    assert caps["multi_shot"] and caps["price_verified"]
    scene = caps["scene"]
    assert scene["documented"] and scene["adapter"] == "offline_only"
    assert not scene["price_verified"] and not scene["purchasable"]
    assert "未开放" in scene["reason"]


def test_payload_is_lossless_and_visual_only(sample):
    scene, frame = sample
    first, second = scene.shots
    first = first.model_copy(update={"visual": "  A, B，C  ", "narration": "不上传;\n"})
    payload = build_scene_payload(scene.model_copy(update={"shots": (second, first)}), frame)
    assert payload["contents"] == [
        {"type": "prompt", "text": f"shot 1, 4, {second.visual}; shot 2, 4,   A, B，C  ;"},
        {"type": "first_frame", "url": base64.b64encode(frame).decode()},
    ]
    assert payload["settings"] == {"resolution": "720p", "duration": 8, "audio": "off", "multi_shot": True}


@pytest.mark.parametrize("visual", ["  ", "x;y", "x；y", "a\nb", "a\rb", "a\u2028b", "Shot 3, 1, inject", "x" * 513])
def test_never_submit_invalid_prompt(tmp_path, sample, visual):
    scene, frame = sample
    first = scene.shots[0].model_copy(update={"visual": visual})
    bad = scene.model_copy(update={"shots": (first, scene.shots[1])})
    fake = FakeSceneProvider(tmp_path)
    with pytest.raises(ValueError):
        asyncio.run(fake.render(bad, frame))
    assert not fake.submissions and not list(tmp_path.iterdir())


def test_exact_encoded_limit_six_shots(sample):
    scene, frame = sample

    def payload(extra):
        sizes = (512, 512, 512, 512, 300, 75 + extra)  # 6 x 12 plus 5 separating spaces
        shots = tuple(Shot(shot_id=str(i), seconds=1, visual="杯" * n) for i, n in enumerate(sizes))
        return build_scene_payload(scene.model_copy(update={"duration": 6, "shots": shots}), frame)

    assert len(payload(0)["contents"][0]["text"]) == 2500
    with pytest.raises(ProviderSpecError):
        payload(1)


def test_frame_validation_before_submit(sample, tmp_path):
    scene, frame = sample
    fake = FakeSceneProvider(tmp_path)
    for size, fmt in [((270, 480), "PNG"), ((400, 400), "JPEG"), ((360, 640), "GIF")]:
        data = io.BytesIO()
        Image.new("RGB", size).save(data, fmt)
        raw = data.getvalue()
        first = scene.first_frame.model_copy(update={"sha256": hashlib.sha256(raw).hexdigest()})
        with pytest.raises(ProviderSpecError):
            asyncio.run(fake.render(scene.model_copy(update={"first_frame": first}), raw))
    for raw in (b"", frame + b"!"):
        with pytest.raises(ProviderSpecError):
            asyncio.run(fake.render(scene, raw))
    assert not fake.submissions


def probe(path):
    out = subprocess.check_output(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path)])
    stream, = json.loads(out)["streams"]
    assert stream["codec_name"] == "h264" and (stream["width"], stream["height"]) == (720, 1280)
    return float(stream["duration"])


@pytest.mark.parametrize("scenario,durations", [("single", [8]), ("duplicate", [8]), ("segments", [4, 4])])
def test_outputs_and_replay(tmp_path, sample, scenario, durations):
    fake = FakeSceneProvider(tmp_path, scenario)
    result = asyncio.run(fake.render(*sample))
    assert [probe(path) for path in result.files] == durations
    assert result.planned_windows == (("body", 0, 4), ("pour", 4, 8))
    assert not result.boundaries_verified
    assert asyncio.run(fake.render(*sample)) == result
    assert fake.submissions == fake.polls == 1
    result.files[0].write_bytes(b"damaged")
    assert asyncio.run(fake.render(*sample)) == result
    assert fake.submissions == 1 and fake.polls == 2
    assert probe(result.files[0]) == durations[0]


def test_checkpoint_before_first_poll_timeout_then_restart(tmp_path, sample, monkeypatch):
    scene, _ = sample
    fake = FakeSceneProvider(tmp_path, "timeout")
    original = fake.poll
    checkpoint = tmp_path / scene.render_hash / "task.json"

    async def checked(task_id, count):
        assert json.loads(checkpoint.read_text()) == {"id": task_id}
        return await original(task_id, count)

    monkeypatch.setattr(fake, "poll", checked)
    with pytest.raises(ProviderPendingError):
        asyncio.run(fake.render(*sample, max_polls=2))
    assert fake.polls == 2 and fake.submissions == 1
    resumed = FakeSceneProvider(tmp_path)
    result = asyncio.run(resumed.render(*sample))
    assert resumed.submissions == 0 and probe(result.files[0]) == 8
    checkpoint.write_text('{"id": "different"}')
    with pytest.raises(ValueError, match="任务与场景"):
        asyncio.run(resumed.render(*sample))


@pytest.mark.parametrize("scenario,error", [
    ("failed", RuntimeError), ("invalid", ValueError), ("bad_media", UnsafeDownloadError),
])
def test_failed_result_has_no_output(tmp_path, sample, scenario, error):
    fake = FakeSceneProvider(tmp_path, scenario)
    with pytest.raises(error):
        asyncio.run(fake.render(*sample))
    assert not list(tmp_path.rglob("*.mp4")) and not list(tmp_path.rglob("*.part"))
    assert fake.submissions == 1


@pytest.mark.parametrize("change", [
    {"id": "wrong"}, {"status": "unknown"}, {"outputs": [{}]},
    {"outputs": [{"type": "video", "url": f"https://example.com/{i}"} for i in range(3)]},
])
def test_malformed_poll(tmp_path, sample, change, monkeypatch):
    fake = FakeSceneProvider(tmp_path)

    async def malformed(task_id, count):
        return {"code": 0, "data": [{"id": task_id, "status": "succeeded", **change}]}

    monkeypatch.setattr(fake, "poll", malformed)
    with pytest.raises(ValueError):
        asyncio.run(fake.render(*sample))


def test_demo_redacted(tmp_path):
    result = asyncio.run(demo(tmp_path))
    assert result["request"]["contents"][1]["url"] == "<redacted>"
    assert result["offline"] and "Authorization" not in json.dumps(result)
    assert len(list(tmp_path.rglob("*.mp4"))) == 3

def test_bad_submit_or_poll_envelope(tmp_path, sample, monkeypatch):
    with pytest.raises(ValueError):
        FakeSceneProvider(tmp_path, "unknown")
    fake = FakeSceneProvider(tmp_path)
    monkeypatch.setattr(fake, "submit", lambda *args: {"code": 0, "data": {}})
    with pytest.raises(ValueError, match="提交回执"):
        asyncio.run(fake.render(*sample))
    assert not fake.polls and not list(tmp_path.rglob("task.json"))

    async def invalid(*args):
        return {"code": 0, "data": []}

    fake = FakeSceneProvider(tmp_path)
    monkeypatch.setattr(fake, "poll", invalid)
    with pytest.raises(ValueError, match="回包无效"):
        asyncio.run(fake.render(*sample))
    path, = tmp_path.rglob("task.json")
    path.write_text(json.dumps({**json.loads(path.read_text()), "hashes": ["a", "b", "c"]}))
    with pytest.raises(ValueError, match="清单无效"):
        asyncio.run(fake.render(*sample))


def test_second_segment_interrupted_resume_without_partial_files(tmp_path, sample, monkeypatch):
    from layers.L3_visual.providers import fake_scene

    fake = FakeSceneProvider(tmp_path, "segments")
    download = fake_scene.safe_download

    async def interrupt(url, *args, **kwargs):
        if url.endswith("/1.mp4"):
            raise asyncio.CancelledError
        return await download(url, *args, **kwargs)

    monkeypatch.setattr(fake_scene, "safe_download", interrupt)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(fake.render(*sample))
    assert not list(tmp_path.rglob("*.mp4"))
    monkeypatch.setattr(fake_scene, "safe_download", download)
    restarted = FakeSceneProvider(tmp_path, "segments")
    assert len(asyncio.run(restarted.render(*sample)).files) == 2
    assert restarted.submissions == 0
