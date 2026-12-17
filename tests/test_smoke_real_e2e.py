"""Tests for scripts/smoke_real_e2e.py (cost cap refusal + fake-pipeline E2E report output)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.smoke_real_e2e import estimate_upfront_cost, main, run_smoke


def test_smoke_refuses_when_upfront_cost_exceeds_max_cost(tmp_path: Path, capsys):
    est = estimate_upfront_cost(2)
    assert est > 0.5
    rc = main(
        [
            "--theme",
            "测试超预算拦截",
            "--clips",
            "2",
            "--max-cost",
            "0.5",
            "--output-dir",
            str(tmp_path),
            "--fake",
        ]
    )
    assert rc == 2
    err = capsys.readouterr().err
    assert "超过上限" in err
    # Must refuse BEFORE creating any output files
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_smoke_refuses_after_storyboard_when_actual_cost_exceeds_cap(tmp_path: Path, monkeypatch):
    # Bypass upfront check with a tiny estimate, then let real 3-clip storyboard exceed max_cost
    monkeypatch.setattr("scripts.smoke_real_e2e.estimate_upfront_cost", lambda *a, **k: 0.1)
    with pytest.raises(RuntimeError, match="超过上限"):
        await run_smoke(
            theme="分镜成本超限测试",
            clips=3,
            choice=2,
            max_cost=1.0,
            output_dir=str(tmp_path),
            fake=True,
        )


@pytest.mark.asyncio
async def test_smoke_fake_mode_produces_video_and_quality_reports(tmp_path: Path):
    res = await run_smoke(
        theme="为什么很多人越自律越焦虑",
        style="hot_news_commentary",
        clips=3,
        choice=2,
        max_cost=20.0,  # 3 clips priced for the default Kling 4.0 Flash, not the old Turbo price
        output_dir=str(tmp_path),
        fake=True,
    )
    video_path = Path(res["video_path"])
    qr_json = Path(res["quality_report_json"])
    qr_md = Path(res["quality_report_md"])

    assert video_path.is_file() and video_path.stat().st_size > 10_000
    assert qr_json.is_file()
    assert qr_md.is_file()

    data = json.loads(qr_json.read_text(encoding="utf-8"))
    assert data["warnings"] == []
    assert data["metrics"]["total_clips"] == 3
    assert data["metrics"]["caption_source"] == "tts_timestamps"
    assert -15.0 <= float(data["metrics"]["loudness_lufs"]) <= -13.0

    md_text = qr_md.read_text(encoding="utf-8")
    assert "成片质量报告" in md_text
    assert "loudness_lufs" in md_text
