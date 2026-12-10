"""Round 2 Step 9: A/B provider script on the fake pipeline (no paid calls)."""
from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path

import pytest

from config.settings import get_settings
from services.generation.fakes import uninstall_fake_pipeline

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "scripts" / "ab_storyboards" / "sample_3clips.json"


def _load_script():
    spec = importlib.util.spec_from_file_location("ab_providers", ROOT / "scripts" / "ab_providers.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def ab(monkeypatch, tmp_path):
    monkeypatch.setattr(get_settings(), "output_dir", tmp_path)
    monkeypatch.setattr(get_settings(), "video_provider_fallback", "")
    yield _load_script()
    uninstall_fake_pipeline()


def _args(**kw) -> argparse.Namespace:
    base = {"storyboard": str(SAMPLE), "providers": "kling,kling4_flash", "max_cost": 100.0,
            "repeat": 1, "fake": True, "output_dir": ""}
    base.update(kw)
    return argparse.Namespace(**base)


@pytest.mark.asyncio
async def test_ab_refuses_when_estimate_exceeds_max_cost(ab, tmp_path):
    rc = await ab.main_async(_args(max_cost=0.01, output_dir=str(tmp_path / "x")))
    assert rc == 2
    assert not (tmp_path / "x").exists()


@pytest.mark.asyncio
async def test_ab_fake_run_produces_videos_report_and_blind_page(ab, tmp_path):
    out = tmp_path / "ab"
    rc = await ab.main_async(_args(output_dir=str(out)))
    assert rc == 0
    report = json.loads((out / "ab_report.json").read_text(encoding="utf-8"))
    assert [r["provider"] for r in report["results"]] == ["kling", "kling4_flash"]
    for r in report["results"]:
        assert (out / r["video"]).is_file()
        assert r["failed_clips"] == 0 and r["cost_cny"] > 0
    flash = report["results"][1]
    # 7s clip is legal for 4.0 Flash, so no duration warning; legacy kling snaps 7→5 / 6→5
    assert all(c["duration"] in (5.0, 6.0, 7.0) for c in flash["clips"])
    assert [c["duration"] for c in flash["clips"]] == [5.0, 7.0, 6.0]
    assert flash["clips"][0]["refs"] == 2 and flash["clips"][0]["audio"] is True
    assert any(w["code"] == "DURATION_ADJUSTED" for w in report["results"][0]["warnings"])
    page = (out / "ab_compare.html").read_text(encoding="utf-8")
    assert "揭晓模型" in page and "可灵 4.0 Flash" in page  # names only inside the hidden mapping
    assert "<h2>A</h2>" in page and "<h2>B</h2>" in page
    md = (out / "ab_report.md").read_text(encoding="utf-8")
    assert "假管线模式" in md
