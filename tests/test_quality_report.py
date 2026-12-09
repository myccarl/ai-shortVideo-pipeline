"""Unit tests for QualityReport collector, formatting, and storyboard metadata persistence."""
from __future__ import annotations

import pytest
from sqlalchemy import BigInteger, create_engine
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from db.models import Base, Storyboard
from services.generation.persistence import GenerationPersistence
from services.generation.quality import QualityReport


@compiles(JSONB, "sqlite")
def _j(_t, _c, **_k):
    return "JSON"


@compiles(BigInteger, "sqlite")
def _b(_t, _c, **_k):
    return "INTEGER"


@compiles(ARRAY, "sqlite")
def _a(_t, _c, **_k):
    return "JSON"


def test_quality_report_warn_metric_roundtrip_and_formatting():
    qr = QualityReport()
    assert qr.format_feishu_line() == ""

    qr.warn("bgm_missing", "未找到配乐素材", {"mood": "cyberpunk"})
    qr.warn("TAIL_FRAME_FAILED", "抽尾帧失败", {"clip_no": 1})
    qr.metric("duration_sec", 15.2)
    qr.metric("loudness_lufs", -14.1)

    data = qr.to_dict()
    assert data["warning_count"] == 2
    assert data["warnings"][0]["code"] == "BGM_MISSING"
    assert data["metrics"]["loudness_lufs"] == -14.1

    restored = QualityReport.from_dict(data)
    assert len(restored.warnings) == 2
    assert restored.metrics["duration_sec"] == 15.2

    line = restored.format_feishu_line()
    assert "本次成片有 2 项降级" in line
    assert "BGM_MISSING" in line
    assert "TAIL_FRAME_FAILED" in line

    md = restored.to_markdown()
    assert "# 成片质量报告" in md
    assert "`loudness_lufs`" in md
    assert "BGM_MISSING" in md


@pytest.mark.asyncio
async def test_persistence_saves_quality_report_in_storyboard_metadata():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sync_factory = sessionmaker(engine, expire_on_commit=False)

    class _Sess:
        def __init__(self):
            self._s = sync_factory()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            self._s.close()
            return False

        async def get(self, cls, pk):
            return self._s.get(cls, pk)

        async def commit(self):
            self._s.commit()

        def add(self, obj):
            self._s.add(obj)

    class _Factory:
        def __call__(self):
            return _Sess()

    sf = _Factory()
    async with sf() as s:
        s.add(Storyboard(id="SB_QR_1", title="质量测试", theme="t", style_name="hot_news_commentary", status="in_progress"))
        await s.commit()

    persistence = GenerationPersistence(session_factory=sf)
    qr = QualityReport()
    qr.warn("BGM_FALLBACK", "使用兜底配乐")
    qr.metric("duration_sec", 10.0)
    await persistence.update_storyboard_metadata("SB_QR_1", {"quality_report": qr.to_dict()})

    async with sf() as s:
        sb = await s.get(Storyboard, "SB_QR_1")
        assert sb is not None
        assert sb.storyboard_metadata["quality_report"]["warning_count"] == 1
        assert sb.storyboard_metadata["quality_report"]["metrics"]["duration_sec"] == 10.0
    engine.dispose()
