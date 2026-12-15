"""Round 2: provider capability registry, fallback chain and the verified Kling 3.0 / 4.0 Flash payloads."""
from __future__ import annotations

import pytest

from config.settings import get_settings
from layers.L3_visual.providers import kling3, registry
from layers.L3_visual.providers.base import VideoResult
from layers.L3_visual.providers.registry import ProviderCapabilities


@pytest.fixture
def fake_providers(monkeypatch):
    calls: list[dict] = []

    def make(name: str, *, fail: bool = False):
        async def fn(**kw):
            calls.append({"provider": name, **kw})
            if fail:
                raise RuntimeError(f"{name} boom")
            return VideoResult(url="u", local_path=kw["output_path"], duration_sec=kw["duration_sec"], model=name)
        return fn

    registry._ensure_builtin()
    registry.register(
        ProviderCapabilities(name="t_basic", label="Basic", model="b", durations=(5, 10), fake=True),
        make("t_basic"),
        lambda d: 1.0 if d < 10 else 2.0,
    )
    registry.register(
        ProviderCapabilities(
            name="t_pro", label="Pro", model="p", durations=tuple(range(3, 16)),
            max_ref_images=2, native_audio="always", fake=True,
        ),
        make("t_pro"),
        lambda d: 0.5 * d,
    )
    registry.register(
        ProviderCapabilities(name="t_broken", label="Broken", model="x", durations=(5,), fake=True),
        make("t_broken", fail=True),
        lambda d: 9.0,
    )
    monkeypatch.setattr(get_settings(), "video_provider_fallback", "")
    yield calls
    for n in ("t_basic", "t_pro", "t_broken"):
        registry.unregister(n)


def test_clamp_duration_picks_nearest_and_prefers_longer_on_tie(fake_providers):
    assert registry.clamp_duration("t_basic", 7) == 5
    assert registry.clamp_duration("t_basic", 7.5) == 10  # tie → longer, narration still fits
    assert registry.clamp_duration("t_basic", 12) == 10
    assert registry.clamp_duration("t_pro", 7) == 7
    assert registry.clamp_duration("t_pro", 30) == 15


def test_estimate_cost_uses_clamped_duration(fake_providers):
    assert registry.estimate_cost("t_basic", 8) == 2.0
    assert registry.estimate_cost("t_pro", 8) == 4.0


@pytest.mark.anyio
async def test_generate_video_trims_refs_and_warns_on_duration_change(fake_providers, tmp_path):
    res = await registry.generate_video(
        image_path="f.png", prompt="p", output_path=str(tmp_path / "o.mp4"), duration_sec=7,
        ref_image_paths=["a.png", "b.png", "c.png"], provider="t_basic",
    )
    assert fake_providers[-1]["duration_sec"] == 5
    assert fake_providers[-1]["ref_image_paths"] == []  # basic takes no extra refs
    assert res.provider == "t_basic" and res.cost_cny == 1.0
    assert [c for c, _ in res.provider_warnings] == ["DURATION_ADJUSTED"]

    res2 = await registry.generate_video(
        image_path="f.png", prompt="p", output_path=str(tmp_path / "o2.mp4"), duration_sec=7,
        ref_image_paths=["a.png", "b.png", "c.png"], provider="t_pro",
    )
    assert fake_providers[-1]["ref_image_paths"] == ["a.png", "b.png"]
    assert res2.ref_images_used == 2 and res2.has_audio is True and res2.provider_warnings == []


@pytest.mark.anyio
async def test_generate_video_falls_back_in_configured_order(fake_providers, tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "video_provider_fallback", "t_broken, t_pro")
    res = await registry.generate_video(
        image_path="f.png", prompt="p", output_path=str(tmp_path / "o.mp4"), duration_sec=5, provider="t_broken",
    )
    assert [c["provider"] for c in fake_providers] == ["t_broken", "t_pro"]
    assert res.provider == "t_pro"
    assert ("PROVIDER_FALLBACK" in [c for c, _ in res.provider_warnings])


@pytest.mark.anyio
async def test_generate_video_raises_when_every_provider_fails(fake_providers, tmp_path):
    with pytest.raises(RuntimeError, match="所有视频模型都失败"):
        await registry.generate_video(
            image_path="f.png", prompt="p", output_path=str(tmp_path / "o.mp4"), provider="t_broken",
        )


def test_builtin_capabilities_match_verified_docs():
    caps = {c.name: c for c in registry.list_providers()}
    assert caps["kling"].durations == (5, 10)
    assert caps["kling3"].durations == tuple(range(3, 16)) and caps["kling3"].verified
    assert caps["kling4_flash"].max_ref_images == 9 and caps["kling4_flash"].native_audio == "always"
    assert caps["atlascloud"].durations == tuple(range(4, 16)) and not caps["atlascloud"].price_verified
    assert not caps["muapi"].verified and not caps["uberllm"].verified
    d = caps["kling4_flash"].to_dict()
    assert d["min_duration"] == 3 and d["max_duration"] == 20 and d["cost_cny_per_sec"] > 0


def test_kling30_payload_follows_official_schema(tmp_path):
    img = tmp_path / "f.png"
    img.write_bytes(b"png")
    p = kling3.build_kling30_payload(image_path=str(img), prompt="hello", duration_sec=7, resolution="720p", native_audio=False)
    assert [c["type"] for c in p["contents"]] == ["prompt", "first_frame"]
    assert p["settings"] == {"resolution": "720p", "duration": 7, "audio": "off", "multi_shot": False}


def test_kling40_flash_payload_caps_images_and_references_them(tmp_path):
    img = tmp_path / "f.png"
    img.write_bytes(b"png")
    refs = []
    for i in range(12):
        r = tmp_path / f"r{i}.png"
        r.write_bytes(b"png")
        refs.append(str(r))
    p, n = kling3.build_kling40_flash_payload(
        image_path=str(img), prompt="hello", duration_sec=12, aspect_ratio="9:16", ref_image_paths=refs + ["missing.png"],
    )
    assert n == 9
    types = [c["type"] for c in p["contents"]]
    assert types.count("first_frame") == 1 and types.count("refer_image") == 9
    assert "@ref_9" in p["contents"][0]["text"]
    assert p["settings"]["audio"] == "native" and p["settings"]["duration"] == 12 and p["settings"]["aspect_ratio"] == "9:16"


class _Resp:
    def __init__(self, data=None, content=b"mp4"):
        self._d = data
        self.content = content

    def json(self):
        return self._d

    def raise_for_status(self):
        return None


class _Client:
    def __init__(self, polls):
        self.polls = list(polls)
        self.posted: list = []
        self.got: list = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, headers=None, json=None):
        self.posted.append((url, headers, json))
        return _Resp({"code": 0, "data": {"id": "T1", "status": "submitted"}})

    async def get(self, url, params=None, headers=None, timeout=None):
        self.got.append((url, params))
        if params:
            return _Resp(self.polls.pop(0))
        return _Resp(content=b"video-bytes")


@pytest.mark.anyio
async def test_kling30_submit_poll_download_with_bearer_key(tmp_path, monkeypatch):
    img = tmp_path / "f.png"
    img.write_bytes(b"png")
    client = _Client([
        {"code": 0, "data": [{"id": "T1", "status": "processing"}]},
        {"code": 0, "data": [{"id": "T1", "status": "succeeded", "outputs": [{"type": "video", "url": "https://v/1.mp4", "duration": "6"}]}]},
    ])
    monkeypatch.setattr(kling3.httpx, "AsyncClient", lambda **kw: client)
    monkeypatch.setattr(kling3.asyncio, "sleep", lambda s: _noop())
    monkeypatch.setattr(get_settings(), "kling_api_key", "test-key")
    out = tmp_path / "o.mp4"
    res = await kling3.kling30_image_to_video(image_path=str(img), prompt="p", output_path=str(out), duration_sec=6)
    url, headers, body = client.posted[0]
    assert url.endswith("/image-to-video/kling-3.0")
    assert headers["Authorization"] == "Bearer test-key"
    assert client.got[0][0].endswith("/tasks") and client.got[0][1] == {"task_ids": "T1"}
    assert out.read_bytes() == b"video-bytes"
    assert res.duration_sec == 6.0 and res.task_id == "T1"


@pytest.mark.anyio
async def test_kling_new_api_requires_api_key(tmp_path, monkeypatch):
    img = tmp_path / "f.png"
    img.write_bytes(b"png")
    monkeypatch.setattr(get_settings(), "kling_api_key", "")
    with pytest.raises(kling3.KlingApiKeyMissing):
        await kling3.kling40_flash_image_to_video(image_path=str(img), prompt="p", output_path=str(tmp_path / "o.mp4"))


@pytest.mark.anyio
async def test_kling_task_failure_raises(tmp_path, monkeypatch):
    img = tmp_path / "f.png"
    img.write_bytes(b"png")
    client = _Client([{"code": 0, "data": [{"id": "T1", "status": "failed", "message": "risk control"}]}])
    monkeypatch.setattr(kling3.httpx, "AsyncClient", lambda **kw: client)
    monkeypatch.setattr(kling3.asyncio, "sleep", lambda s: _noop())
    monkeypatch.setattr(get_settings(), "kling_api_key", "test-key")
    with pytest.raises(RuntimeError, match="risk control"):
        await kling3.kling30_image_to_video(image_path=str(img), prompt="p", output_path=str(tmp_path / "o.mp4"))


async def _noop():
    return None


def test_new_api_domain_follows_account_region(monkeypatch):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "kling_api_base_url", "")
    monkeypatch.setattr(cfg, "kling_base_url", "https://api-beijing.klingai.com")
    assert kling3._base_url() == "https://api-beijing.klingai.com"
    monkeypatch.setattr(cfg, "kling_api_base_url", "https://api-singapore.klingai.com/")
    assert kling3._base_url() == "https://api-singapore.klingai.com"


def test_kling40_flash_uses_cny_price_when_set(monkeypatch):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "kling40_flash_cny_per_sec", 0.6)
    assert registry.estimate_cost("kling4_flash", 5) == 3.0
    monkeypatch.setattr(cfg, "kling40_flash_cny_per_sec", 0.0)
    assert registry.estimate_cost("kling4_flash", 5) == round(cfg.kling40_flash_usd_per_sec * cfg.usd_cny_rate * 5, 4)


def test_image30_payload_follows_official_schema(tmp_path):
    ref = tmp_path / "r.png"
    ref.write_bytes(b"png")
    p = kling3.build_image30_payload(prompt="a man walking", ref_image_path=str(ref), aspect_ratio="9:16")
    assert [c["type"] for c in p["contents"]] == ["prompt", "refer_image"]
    assert p["settings"] == {"result_type": "single", "n": 1, "resolution": "1k", "aspect_ratio": "9:16"}
    p2 = kling3.build_image30_payload(prompt="x", ref_image_path=None, aspect_ratio="9:16")
    assert [c["type"] for c in p2["contents"]] == ["prompt"]


def test_kling40_flash_payload_without_first_frame_uses_refs_only(tmp_path):
    ref = tmp_path / "r.png"
    ref.write_bytes(b"png")
    p, n = kling3.build_kling40_flash_payload(
        image_path=None, prompt="a man walking", duration_sec=4, aspect_ratio="9:16",
        ref_image_paths=[str(ref)], ref_note="match {ids} exactly",
    )
    types = [c["type"] for c in p["contents"]]
    assert types == ["prompt", "refer_image"] and n == 1
    assert p["contents"][0]["text"].endswith("match @ref_1 exactly")
