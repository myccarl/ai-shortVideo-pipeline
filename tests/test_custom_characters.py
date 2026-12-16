"""User-created characters: the yaml presets become read-only examples (phase 1 of the subject library)."""
from __future__ import annotations

import base64

import httpx
import pytest

from layers.L2_creative import character_manager as char_mgr
from layers.L2_creative.schemas import SceneShot
from layers.L3_visual.providers import registry as video_registry
from layers.L3_visual.providers.base import ProviderSpecError, VideoResult
from services.characters import store as char_store
from tests.test_round2_engine import PNG_1PX
from tests.test_web_api import web_env  # noqa: F401 - pytest fixture

BASE = "/api/v1/web/characters"
PDF = base64.b64encode(b"%PDF-1.4 consent").decode()


def _body(name: str = "小满", **extra) -> dict:
    return {
        "display_name": name,
        "visual_tags": "young woman, short black bob hair, round glasses, mustard yellow raincoat",
        "description": "奶茶店店主，品牌 IP",
        "profile": {"identity": {"age": "26", "profession": "店主"}, "props": {"items": ["奶茶杯"]}},
        **extra,
    }


@pytest.mark.asyncio
async def test_create_edit_and_use_in_a_project(web_env):
    client: httpx.AsyncClient = web_env["client"]

    created = await client.post(BASE, json=_body())
    assert created.status_code == 201, created.text
    c = created.json()
    key = c["key"]
    assert key.startswith("c_") and c["builtin"] is False and c["usable"] is True
    assert c["profile"]["identity"]["age"] == "26" and c["profile"]["props"]["items"] == ["奶茶杯"]

    # listed after the examples, and offered when creating a project
    lib = (await client.get(BASE)).json()
    keys = [x["key"] for x in lib["characters"]]
    assert keys.index(key) > keys.index("su_wan") and lib["characters"][0]["builtin"] is True
    opts = (await client.get("/api/v1/web/options")).json()
    assert any(o["value"] == key and o["builtin"] is False for o in opts["characters"])

    # the pipeline sees it (prompt building / storyboard validation use the sync manager)
    assert char_mgr.get_character(key).display_name == "小满"
    assert SceneShot.model_fields["character_id"]  # schema still importable
    edited = await client.patch(f"{BASE}/{key}", json={"display_name": "小满老板", "visual_tags": "short bob hair"})
    assert edited.status_code == 200 and edited.json()["display_name"] == "小满老板"
    assert char_mgr.get_character(key).visual_tags == "short bob hair"

    up = await client.post(f"{BASE}/{key}/assets", json={"view": "front", "filename": "f.png", "data_base64": PNG_1PX})
    assert up.status_code == 201
    assert char_mgr.get_character(key).best_ref_path() is not None

    proj = await client.post("/api/v1/web/projects", json={"theme": "一杯奶茶的故事", "mode": "vertical", "character": key})
    assert proj.status_code == 201, proj.text


@pytest.mark.asyncio
async def test_validation_and_unique_names(web_env):
    client: httpx.AsyncClient = web_env["client"]
    assert (await client.post(BASE, json=_body(display_name=""))).status_code == 400
    assert (await client.post(BASE, json=_body(visual_tags="  "))).status_code == 400
    assert (await client.post(BASE, json=_body(kind="robot"))).status_code == 400
    assert (await client.post(BASE, json=_body(display_name="苏晚"))).status_code == 400  # example name
    assert (await client.post(BASE, json=_body())).status_code == 201
    dup = await client.post(BASE, json=_body())
    assert dup.status_code == 400 and "已经有" in dup.json()["detail"]
    too_many = _body(name="道具多", profile={"props": {"items": [str(i) for i in range(11)]}})
    assert (await client.post(BASE, json=too_many)).status_code == 400


@pytest.mark.asyncio
async def test_examples_are_read_only_but_can_be_copied(web_env):
    client: httpx.AsyncClient = web_env["client"]
    for method, url, kw in (
        ("patch", f"{BASE}/su_wan", {"json": {"display_name": "改名"}}),
        ("delete", f"{BASE}/su_wan", {}),
        ("post", f"{BASE}/su_wan/turnaround", {"json": {"views": ["front"]}}),
    ):
        resp = await getattr(client, method)(url, **kw)
        assert resp.status_code == 400 and "示例角色" in resp.json()["detail"], (method, url)

    copy = await client.post(f"{BASE}/su_wan/copy")
    assert copy.status_code == 201
    c = copy.json()
    assert c["display_name"] == "苏晚（副本）" and c["source_key"] == "su_wan"
    assert {a["view"] for a in c["assets"]} >= {"front", "side"}  # reference pictures come along
    again = (await client.post(f"{BASE}/su_wan/copy")).json()
    assert again["display_name"] == "苏晚（副本2）"
    assert char_mgr.get_character("su_wan").builtin is True  # the example itself is untouched
    assert (await client.get(f"{BASE}/nope")).status_code == 404


@pytest.mark.asyncio
async def test_soft_delete_hides_but_old_projects_still_resolve(web_env):
    client: httpx.AsyncClient = web_env["client"]
    key = (await client.post(BASE, json=_body())).json()["key"]
    assert (await client.delete(f"{BASE}/{key}")).status_code == 204
    assert (await client.delete(f"{BASE}/{key}")).status_code == 404
    assert key not in [c["key"] for c in (await client.get(BASE)).json()["characters"]]
    assert key not in [o["value"] for o in (await client.get("/api/v1/web/options")).json()["characters"]]

    # an existing project's storyboard still validates and resolves the character
    old = char_mgr.get_character(key)
    assert old is not None and old.deleted is True
    assert key in [c.key for c in char_mgr.list_characters(include_deleted=True)]
    # ...but a new project cannot pick it
    proj = await client.post("/api/v1/web/projects", json={"theme": "x", "mode": "vertical", "character": key})
    assert proj.status_code == 400
    # the name is free again
    assert (await client.post(BASE, json=_body())).status_code == 201


@pytest.mark.asyncio
async def test_real_person_needs_consent_before_use(web_env):
    client: httpx.AsyncClient = web_env["client"]
    c = (await client.post(BASE, json=_body(name="王店长", kind="real_person"))).json()
    key = c["key"]
    assert c["usable"] is False and c["consent"] is None

    # photos may be prepared, but nothing can be generated and no project can use it
    up = await client.post(f"{BASE}/{key}/assets", json={"view": "front", "filename": "f.png", "data_base64": PNG_1PX})
    assert up.status_code == 201
    tr = await client.post(f"{BASE}/{key}/turnaround", json={"views": ["front"]})
    assert tr.status_code == 400 and "授权" in tr.json()["detail"]
    assert char_mgr.get_character(key) is None
    assert key not in [o["value"] for o in (await client.get("/api/v1/web/options")).json()["characters"]]
    proj = await client.post("/api/v1/web/projects", json={"theme": "x", "mode": "vertical", "character": key})
    assert proj.status_code == 400

    consent = {"signer": "王某", "scope": "本店抖音短视频，2027 年底前", "filename": "授权书.pdf", "data_base64": PDF}
    unconfirmed = await client.post(f"{BASE}/{key}/consent", json=consent)
    assert unconfirmed.status_code == 400
    bad_ext = await client.post(f"{BASE}/{key}/consent", json={**consent, "confirmed": True, "filename": "a.exe"})
    assert bad_ext.status_code == 400

    ok = await client.post(f"{BASE}/{key}/consent", json={**consent, "confirmed": True})
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["usable"] is True and body["consent"]["signer"] == "王某"
    assert "file" not in body["consent"]  # no server path leaks
    assert str(web_env["output_dir"]) not in ok.text
    assert char_mgr.get_character(key) is not None
    tr = await client.post(f"{BASE}/{key}/turnaround", json={"views": ["front"]})
    assert tr.status_code == 200

    # switching to fictional and back drops the consent
    await client.patch(f"{BASE}/{key}", json={"kind": "fictional"})
    back = (await client.patch(f"{BASE}/{key}", json={"kind": "real_person"})).json()
    assert back["consent"] is None and back["usable"] is False
    assert char_mgr.get_character(key) is None

    fictional = (await client.post(BASE, json=_body(name="虚构"))).json()["key"]
    assert (await client.post(f"{BASE}/{fictional}/consent", json={**consent, "confirmed": True})).status_code == 400


@pytest.mark.asyncio
async def test_turnaround_from_text_only_character(web_env):
    """A character described only in words gets its first pictures from text-to-image."""
    client: httpx.AsyncClient = web_env["client"]
    key = (await client.post(BASE, json=_body())).json()["key"]
    gen = await client.post(f"{BASE}/{key}/turnaround", json={"views": ["front"], "confirm": True})
    assert gen.status_code == 200, gen.text
    cand = gen.json()["candidates"][0]
    assert cand["candidate"]
    adopted = await client.post(f"{BASE}/{key}/candidates/adopt", json={"candidate": cand["candidate"], "view": "front"})
    assert adopted.status_code == 201
    assert char_mgr.get_character(key).best_ref_path() is not None


@pytest.mark.asyncio
async def test_examples_still_work_without_a_database(web_env, monkeypatch):
    client: httpx.AsyncClient = web_env["client"]

    async def down(*a, **k):
        raise ConnectionError("db down")

    monkeypatch.setattr(char_store, "list_custom", down)
    monkeypatch.setattr(char_store, "get_any", down)
    lib = await client.get(BASE)
    assert lib.status_code == 200 and lib.json()["characters"][0]["key"]
    assert (await client.get(f"{BASE}/su_wan")).status_code == 200
    await char_store.refresh_if_stale(ttl_sec=0)  # must not raise


# ── optional character references (Fliq takes none) ─────────────────────────


@pytest.mark.asyncio
async def test_optional_refs_are_dropped_for_providers_without_reference_support(monkeypatch, tmp_path, request):
    calls: list[list[str]] = []

    async def strict_no_refs(**kw):
        if kw["ref_image_paths"]:
            raise ProviderSpecError("首帧模式不能带参考图")
        calls.append(kw["ref_image_paths"])
        return VideoResult(url="", local_path=kw["output_path"], model="t")

    async def takes_refs(**kw):
        calls.append(kw["ref_image_paths"])
        return VideoResult(url="", local_path=kw["output_path"], model="t")

    from config.settings import get_settings

    monkeypatch.setattr(get_settings(), "video_provider_fallback", "")
    caps = video_registry.ProviderCapabilities
    video_registry.register(
        caps(name="t_strict0", label="Strict0", model="s", durations=(4,), strict_spec=True, fake=True),
        strict_no_refs, lambda d: 0.0,
    )
    video_registry.register(
        caps(name="t_refs2", label="Refs2", model="r", durations=(5,), max_ref_images=2, fake=True),
        takes_refs, lambda d: 0.0,
    )
    request.addfinalizer(lambda: [video_registry.unregister(n) for n in ("t_strict0", "t_refs2")])
    from layers.L3_visual import image_to_video as i2v

    out = str(tmp_path / "o.mp4")
    res = await i2v.image_to_video("f.png", "p", out, duration_sec=4, character_ref_path="hero.png", provider="t_strict0")
    assert calls[-1] == [] and any(code == "REF_IMAGES_DROPPED" for code, _ in res.provider_warnings)

    await i2v.image_to_video("f.png", "p", out, duration_sec=5, character_ref_path="hero.png", provider="t_refs2")
    assert calls[-1] == ["hero.png"]

    # explicit references keep the strict behaviour: reported, not silently dropped
    with pytest.raises(ProviderSpecError):
        await i2v.image_to_video("f.png", "p", out, duration_sec=4, ref_image_paths=["a.png"], provider="t_strict0")
