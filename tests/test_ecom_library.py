"""Merchant library for e-commerce videos: saved products and brand kits (phase 2)."""
from __future__ import annotations

import pytest

from services.ecom import branding, library, web_jobs
from tests.test_ecom_web import HAS_FFMPEG, _b64, _png, _wait, client, env  # noqa: F401 - fixtures
from tests.test_web_api import quota_db  # noqa: F401 - required by client in this module too

BASE = "/api/v1/web/ecom"
LOGO = _b64(_png((230, 60, 40)))


def _product(**over) -> dict:
    return {
        "title": "便携榨汁杯",
        "details": "无线充电，6 叶刀头",
        "price": "¥59",
        "cta": "点击下方小黄车",
        "images": [{"filename": "a.png", "data_base64": _b64(_png())}],
        **over,
    }


# ── products ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_product_crud_and_images(client):
    created = await client.post(f"{BASE}/products", json=_product())
    assert created.status_code == 201, created.text
    p = created.json()
    pid = p["id"]
    assert pid.startswith("p_") and p["image_count"] == 1 and p["cta"] == "点击下方小黄车"
    img = await client.get(p["image_urls"][0])
    assert img.status_code == 200 and img.content.startswith(b"\x89PNG")

    edited = await client.patch(f"{BASE}/products/{pid}", json={"price": "¥49"})
    assert edited.status_code == 200 and edited.json()["price"] == "¥49" and edited.json()["image_count"] == 1
    two = await client.patch(
        f"{BASE}/products/{pid}",
        json={"images": [{"filename": "b.png", "data_base64": _b64(_png())}] * 2},
    )
    assert two.json()["image_count"] == 2

    assert [x["id"] for x in (await client.get(f"{BASE}/products")).json()["products"]] == [pid]
    assert (await client.delete(f"{BASE}/products/{pid}")).status_code == 204
    assert (await client.get(f"{BASE}/products")).json()["products"] == []
    assert (await client.get(f"{BASE}/products/{pid}")).status_code == 404


@pytest.mark.asyncio
async def test_product_validation_matches_job_rules(client):
    assert (await client.post(f"{BASE}/products", json=_product(title=" "))).status_code == 400
    assert (await client.post(f"{BASE}/products", json=_product(images=[]))).status_code == 400
    bad = [{"filename": "a.png", "data_base64": _b64(b"<html>no</html>")}]
    assert (await client.post(f"{BASE}/products", json=_product(images=bad))).status_code == 400
    for bad_id in ("../x", "p_123", "p_zzzzzzzzzz"):
        assert (await client.get(f"{BASE}/products/{bad_id}")).status_code == 404
        assert (await client.get(f"{BASE}/products/{bad_id}/images/0")).status_code == 404


@pytest.mark.asyncio
async def test_job_from_a_saved_product_reuses_its_photos(client):
    pid = (await client.post(f"{BASE}/products", json=_product())).json()["id"]
    resp = await client.post(f"{BASE}/jobs", json={"title": "便携榨汁杯", "product_id": pid, "budget_cny": 5})
    assert resp.status_code == 201, resp.text
    job = resp.json()
    assert job["spec"]["product_id"] == pid and len(job["image_urls"]) == 1
    web_jobs._TASKS[job["job_id"]].cancel()

    gone = await client.post(f"{BASE}/jobs", json={"title": "x", "product_id": "p_0000000000"})
    assert gone.status_code == 400 and "商品库" in gone.json()["detail"]


# ── brand kits ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_brand_kit_crud_default_and_logo(client):
    first = (await client.post(f"{BASE}/brand-kits", json={"name": "满杯", "slogan": "好喝不贵"})).json()
    assert first["is_default"] is True and first["has_logo"] is False  # the first kit is the default
    second = (await client.post(f"{BASE}/brand-kits", json={"name": "副牌", "is_default": True})).json()
    kits = (await client.get(f"{BASE}/brand-kits")).json()
    assert [k["id"] for k in kits["brand_kits"]] == [second["id"], first["id"]]
    assert [k["is_default"] for k in kits["brand_kits"]] == [True, False]
    assert {p["value"] for p in kits["logo_positions"]} == set(library.LOGO_POSITIONS)

    for bad in ({"color": "red"}, {"logo_scale": 0.9}, {"logo_position": "middle"}, {"end_card_sec": 9}, {"name": ""}):
        assert (await client.patch(f"{BASE}/brand-kits/{first['id']}", json=bad)).status_code == 400, bad

    up = await client.post(f"{BASE}/brand-kits/{first['id']}/logo", json={"data_base64": LOGO})
    assert up.status_code == 200 and up.json()["has_logo"] is True
    assert (await client.get(up.json()["logo_url"])).content.startswith(b"\x89PNG")
    notimg = await client.post(f"{BASE}/brand-kits/{first['id']}/logo", json={"data_base64": _b64(b"<svg>x</svg>")})
    assert notimg.status_code == 400

    preview = await client.get(first["preview_url"])
    assert preview.status_code == 200 and preview.content.startswith(b"\x89PNG")

    assert (await client.delete(f"{BASE}/brand-kits/{second['id']}")).status_code == 204
    assert [k["id"] for k in (await client.get(f"{BASE}/brand-kits")).json()["brand_kits"]] == [first["id"]]
    missing = await client.post(f"{BASE}/jobs", json=_product(brand_kit_id=second["id"]))
    assert missing.status_code == 400 and "品牌包" in missing.json()["detail"]


def test_brand_preview_leaves_labels_to_the_localized_ui(tmp_path):
    from PIL import Image

    path = branding.render_preview({"end_card": False}, tmp_path / "preview.png")
    with Image.open(path) as preview:
        # Without a logo or end card, only the grey frame and white sheet remain.
        assert len(preview.getcolors()) == 2


@pytest.mark.skipif(not HAS_FFMPEG, reason="需要 ffmpeg / ffprobe")
def test_brand_video_adds_logo_and_end_card(tmp_path):
    import subprocess

    from PIL import Image

    src = tmp_path / "in.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=black:s=360x640:d=1.5:r=24",
                    "-f", "lavfi", "-i", "sine=d=1.5", "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", str(src)], check=True)
    logo = tmp_path / "logo.png"
    Image.new("RGBA", (200, 80), (255, 0, 0, 255)).save(logo)
    kit = {"logo_path": str(logo), "logo_scale": 0.25, "logo_opacity": 1.0, "logo_position": "top_left",
           "color": "#ffd400", "slogan": "好喝", "end_card": True, "end_card_sec": 2.0}
    out = branding.brand_video(str(src), kit, tmp_path / "out.mp4")
    info = branding.probe(out)
    assert (info["width"], info["height"], info["has_audio"]) == (360, 640, True)
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", out],
                               capture_output=True, text=True, check=True).stdout)
    assert 3.3 <= dur <= 3.7
    frame = tmp_path / "f.png"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "0.5", "-i", out, "-frames:v", "1", str(frame)], check=True)
    x, y = branding.logo_xy(kit, (360, 640), (90, 36))
    r, g, _b = Image.open(frame).convert("RGB").getpixel((x + 45, y + 18))
    assert r > 200 and g < 60  # logo is there, in the top-left corner
    with pytest.raises(ValueError):
        branding.brand_video(str(src), {**kit, "logo_path": "", "end_card": False}, tmp_path / "x.mp4")


@pytest.mark.skipif(not HAS_FFMPEG, reason="需要 ffmpeg / ffprobe")
@pytest.mark.asyncio
async def test_branded_job_end_to_end_and_save_as_product(client, monkeypatch):
    monkeypatch.setenv("WEB_FAKE_PIPELINE", "1")
    kit = (await client.post(f"{BASE}/brand-kits", json={"name": "满杯", "slogan": "好喝不贵"})).json()
    await client.post(f"{BASE}/brand-kits/{kit['id']}/logo", json={"data_base64": LOGO})

    job = (await client.post(f"{BASE}/jobs", json={**_product(), "budget_cny": 8, "brand_kit_id": kit["id"]})).json()
    job_id = job["job_id"]
    await _wait(job_id)
    detail = (await client.get(f"{BASE}/jobs/{job_id}")).json()
    assert detail["status"] == "done", detail["error"]
    assert detail["branded"]["kit_id"] == kit["id"] and detail["original_video_url"]
    assert not any("品牌包" in p for p in detail["video_problems"]), detail["video_problems"]

    branded = (await client.get(detail["video_url"])).content
    original = (await client.get(detail["original_video_url"])).content
    assert branded != original and len(original) > 1000
    assert (await client.get(f"{detail['cover_url']}?original=1")).status_code == 200

    # remove the branding again (free), then put it back
    plain = (await client.post(f"{BASE}/jobs/{job_id}/brand", json={"brand_kit_id": None})).json()
    assert plain["branded"] is None and plain["original_video_url"] == ""
    assert (await client.get(plain["video_url"])).content == original
    again = await client.post(f"{BASE}/jobs/{job_id}/brand", json={"brand_kit_id": kit["id"]})
    assert again.status_code == 200 and again.json()["branded"]["kit_id"] == kit["id"]

    saved = await client.post(f"{BASE}/jobs/{job_id}/save-product")
    assert saved.status_code == 201, saved.text
    product = saved.json()
    assert product["source_job_id"] == job_id and product["title"] == "便携榨汁杯" and product["image_count"] == 1
    assert isinstance(product["selling_points"], list)


@pytest.mark.asyncio
async def test_brand_endpoint_refuses_unfinished_jobs(env, client):
    job_id = web_jobs.create_job(web_jobs.validate_request(title="x", details="", images=[("a.png", _png())]),
                                 [("a.png", _png())])
    resp = await client.post(f"{BASE}/jobs/{job_id}/brand", json={"brand_kit_id": None})
    assert resp.status_code == 409
