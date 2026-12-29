"""Starwish 上架入口：解析需求、调用电商管线、成片校验后才交付 MP4；失败/未完成明确提示、不交付成片；
agent 目录组装不带密钥。"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from PIL import Image, ImageDraw

from integrations.starwish import ecom_job as J

ROOT = Path(__file__).resolve().parents[1]
HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _photo(path: Path) -> Path:
    im = Image.new("RGB", (770, 770), (120, 130, 140))
    d = ImageDraw.Draw(im)
    d.rectangle([260, 150, 520, 740], fill=(15, 15, 18))
    im.save(path)
    return path


def _job(tmp_path: Path, params: dict | None = None, request: str = "做一条带货视频", photos: int = 1):
    inp = tmp_path / "in"
    inp.mkdir()
    for i in range(photos):
        _photo(inp / f"p{i}.png")
    req = tmp_path / "request.json"
    req.write_text(json.dumps({"job_id": "job_123", "request": request, "price": 100,
                               "params": params if params is not None else
                               {"title": "男士加绒直筒裤", "details": "加绒加厚，直筒版型，侧边拉链口袋", "price": "¥89"}},
                              ensure_ascii=False), encoding="utf-8")
    return req, inp, tmp_path / "out"


# ── 解析 ──


def test_parse_request_uses_params_and_caps_budget(tmp_path):
    _, inp, _ = _job(tmp_path, photos=8)
    spec = J.parse_request({"job_id": "a/b", "request": "x", "params": {"title": "裤子", "budget_cny": 999}}, inp)
    assert spec.job_id == "starwish-a-b" and spec.title == "裤子" and spec.details == "x"
    assert spec.budget_cny == J.HARD_BUDGET_CAP_CNY and len(spec.images) == J.MAX_IMAGES
    assert any("上限" in n for n in spec.notes) and any("只用前" in n for n in spec.notes)


def test_parse_request_title_from_request_text(tmp_path):
    _, inp, _ = _job(tmp_path)
    spec = J.parse_request({"request": "吉普加绒冲锋裤\n秋冬保暖", "params": {}}, inp)
    assert spec.title == "吉普加绒冲锋裤" and "秋冬保暖" in spec.details


@pytest.mark.parametrize("req,msg", [
    ({"request": "", "params": {}}, "商品标题"),
    ({"request": "x", "params": {"category": "food"}}, "category"),
    ({"request": "x", "params": {"budget_cny": "abc"}}, "budget_cny"),
    ({"request": "x", "params": {"provider": "nope"}}, "未知视频模型"),
])
def test_parse_request_rejects_bad_input(tmp_path, req, msg):
    _, inp, _ = _job(tmp_path)
    with pytest.raises(J.BadRequest, match=msg):
        J.parse_request(req, inp)


@pytest.mark.asyncio
async def test_no_photos_is_bad_request_without_spending(tmp_path, monkeypatch):
    req, inp, out = _job(tmp_path, photos=0)
    called = []
    monkeypatch.setattr("pipeline.ecommerce_video.runner.run_ecom_video", lambda *a, **k: called.append(1))
    code = await J.run_job(req, inp, out, work_root=tmp_path / "work")
    assert code == J.EXIT_BAD_REQUEST and not called
    assert not (out / "video.mp4").exists()
    assert "商品图" in (out / "FAILED.md").read_text(encoding="utf-8")


# ── 端到端（假模式，不花钱）──


@pytest.mark.skipif(not HAS_FFMPEG, reason="需要 ffmpeg/ffprobe")
@pytest.mark.asyncio
async def test_fake_end_to_end_delivers_verified_mp4_and_cost_report(tmp_path):
    req, inp, out = _job(tmp_path)
    code = await J.run_job(req, inp, out, work_root=tmp_path / "work", fake=True)
    assert code == J.EXIT_OK
    assert (out / "video.mp4").is_file() and (out / "cost_report.md").is_file()
    assert not (out / "FAILED.md").exists() and not list(out.glob(".*.part"))
    spec, problems = J.verify_playable_mp4(str(out / "video.mp4"))
    assert problems == [] and spec["video_codec"] == "h264" and spec["audio_codec"]
    report = json.loads((out / "cost_report.json").read_text(encoding="utf-8"))
    assert report["status"] == "delivered" and report["cost"]["total"] <= 12
    md = (out / "cost_report.md").read_text(encoding="utf-8")
    assert "合计" in md and "预估" in md


@pytest.mark.skipif(not HAS_FFMPEG, reason="需要 ffmpeg/ffprobe")
@pytest.mark.asyncio
async def test_pending_video_task_is_reported_incomplete_not_delivered(tmp_path, monkeypatch):
    from layers.L3_visual.providers.base import ProviderPendingError
    from pipeline.ecommerce_video import visual

    real_install = __import__("pipeline.ecommerce_video.fakes", fromlist=["install"]).install

    def install_then_break():
        real_install()

        async def pending(**kw):
            raise ProviderPendingError("Fliq 任务 cgt-1 在 900s 内没有完成，重新运行会接着查")

        monkeypatch.setattr(visual, "image_to_video", pending)

    monkeypatch.setattr("pipeline.ecommerce_video.fakes.install", install_then_break)
    req, inp, out = _job(tmp_path)
    code = await J.run_job(req, inp, out, work_root=tmp_path / "work", fake=True)
    assert code == J.EXIT_INCOMPLETE
    assert not (out / "video.mp4").exists() and not (out / "cover.jpg").exists()
    status = json.loads((out / "status.json").read_text(encoding="utf-8"))
    assert status == {**status, "status": "incomplete", "delivered": False, "resumable": True}
    text = (out / "FAILED.md").read_text(encoding="utf-8")
    assert "未完成" in text and "不会重复提交" in text


@pytest.mark.skipif(not HAS_FFMPEG, reason="需要 ffmpeg/ffprobe")
@pytest.mark.asyncio
async def test_a_late_video_is_collected_within_the_same_order(tmp_path, monkeypatch):
    """The platform calls the tool once and drops its folder: no later run could collect the video."""
    from layers.L3_visual.providers.base import ProviderPendingError
    from pipeline.ecommerce_video import fakes, visual

    real_install, asked = fakes.install, []

    def install_with_a_late_video():
        real_install()
        ready = visual.image_to_video

        async def late(**kw):
            asked.append(kw.get("existing_task"))
            if len(asked) == 1:
                receipt = {"provider": "kling4_flash", "task_id": "job-1", "status": "submitted"}
                Path(f"{kw['output_path']}.kling4_flash.json").write_text(json.dumps(receipt), encoding="utf-8")
                raise ProviderPendingError("kling4_flash 任务 job-1 的视频还没取回", "job-1")
            return await ready(**kw)

        visual.image_to_video = late  # uninstall() puts the real one back

    monkeypatch.setattr(fakes, "install", install_with_a_late_video)
    req, inp, out = _job(tmp_path)
    assert await J.run_job(req, inp, out, work_root=tmp_path / "work", fake=True) == J.EXIT_OK
    assert (out / "video.mp4").is_file() and not (out / "FAILED.md").exists()
    assert asked[:2] == [None, "job-1"]


@pytest.mark.asyncio
async def test_pipeline_error_is_failed_and_removes_stale_video(tmp_path, monkeypatch):
    req, inp, out = _job(tmp_path)
    out.mkdir()
    (out / "video.mp4").write_bytes(b"old")  # 上次残留，不能被当成这次的成片

    async def boom(*a, **k):
        raise RuntimeError("DeepSeek 超时")

    monkeypatch.setattr("pipeline.ecommerce_video.runner.run_ecom_video", boom)
    code = await J.run_job(req, inp, out, work_root=tmp_path / "work")
    assert code == J.EXIT_FAILED and not (out / "video.mp4").exists()
    assert "DeepSeek 超时" in (out / "FAILED.md").read_text(encoding="utf-8")


@pytest.mark.skipif(not HAS_FFMPEG, reason="需要 ffmpeg/ffprobe")
def test_verify_rejects_landscape_and_silent_video(tmp_path):
    p = tmp_path / "land.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=640x360:d=6",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(p)], check=True)
    _, problems = J.verify_playable_mp4(str(p))
    text = "；".join(problems)
    assert "9:16" in text and "音轨" in text
    assert J.verify_playable_mp4(str(tmp_path / "missing.mp4"))[1]


# ── agent 目录 ──


def _load_build():
    import importlib.util

    spec = importlib.util.spec_from_file_location("build_starwish_agent", ROOT / "scripts" / "build_starwish_agent.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_agent_yaml_matches_starwish_schema_rules():
    y = yaml.safe_load((ROOT / "integrations/starwish/agent_template/agent.yaml").read_text(encoding="utf-8"))
    for k in ("name", "version", "description", "price", "max_response_time"):
        assert k in y
    assert y["price"] == "TODO" and y["max_response_time"] == "TODO"  # 本人最后定
    outs = {f["name"]: f for f in y["outputs"]["files"]}
    assert outs["video.mp4"]["required"] and outs["cost_report.md"]["required"]
    tool = y["tools"][0]
    assert tool["run"] == "./tools/ecom-video" and "args" not in tool
    for name, cred in tool["credentials"].items():
        assert cred["hosts"] and "{value}" in cred["header"]
    assert set(y["private"]) >= {"prompt.md", "app/"}
    assert "workspace" not in y or "credentials" not in y["workspace"]


def test_build_agent_copies_code_without_secrets(tmp_path):
    B = _load_build()
    env = tmp_path / ".env"
    env.write_text("VOLCENGINE_TTS_APPID=123456\nVOLCENGINE_TTS_ACCESS_TOKEN=sk-should-not-leak-0000000000\n"
                   "KLING_API_KEY=should-not-leak-1111111111111\nPRODUCT_BUDGET_CNY=12\n", encoding="utf-8")
    dest = B.build("ecommerce-promo-video", tmp_path / "dist", env_file=env)
    assert B.leaked_secrets(dest) == []
    app_env = (dest / "app" / ".env").read_text(encoding="utf-8")
    assert "VOLCENGINE_TTS_APPID=123456" in app_env and "PRODUCT_BUDGET_CNY=12" in app_env
    assert "should-not-leak" not in app_env
    assert "name: ecommerce-promo-video" in (dest / "agent.yaml").read_text(encoding="utf-8")
    assert (dest / "app" / "pipeline" / "ecommerce_video" / "runner.py").is_file()
    assert (dest / "app" / "integrations" / "starwish" / "ecom_job.py").is_file()
    assert not list(dest.rglob("__pycache__")) and not (dest / "app" / "integrations" / "starwish" / "agent_template").exists()
    assert (dest / "tools" / "ecom-video").stat().st_mode & 0o111


def test_build_rejects_bad_name(tmp_path):
    B = _load_build()
    with pytest.raises(SystemExit):
        B.build("Bad_Name", tmp_path)


def test_leak_scan_catches_secret_in_env(tmp_path):
    B = _load_build()
    d = tmp_path / "a"
    (d / "app").mkdir(parents=True)
    (d / "app" / ".env").write_text("KLING_API_KEY=abc\n", encoding="utf-8")
    assert B.leaked_secrets(d)


def test_tool_wrapper_rejects_non_json(tmp_path):
    B = _load_build()
    dest = B.build("ecommerce-promo-video", tmp_path / "dist")
    r = subprocess.run([sys.executable, str(dest / "tools" / "ecom-video"), "--params-json", "not json"],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 2 and json.loads(r.stdout)["status"] == "bad_request"
