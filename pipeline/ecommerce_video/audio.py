"""逐镜头口播：每镜单独合成，拿到精确时长后再决定画面长度，保证音画对齐。"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict
from pathlib import Path

from config.settings import get_settings
from layers.L4_audio.voiceover import synthesize_with_fallback
from pipeline.ecommerce_video.cost import CostLedger
from pipeline.ecommerce_video.models import Shot

log = logging.getLogger(__name__)

_TTS_CONCURRENCY = 2


async def synthesize_shots(shots: list[Shot], work_dir: Path, ledger: CostLedger,
                           voice: str = "", speed: float | None = None, style: str | None = None) -> None:
    """为每个镜头合成口播，回填 audio_path / audio_duration_ms / word_timestamps。"""
    cfg = get_settings()
    voice = voice or cfg.product_voice
    speed = cfg.product_voice_speed if speed is None else speed
    style = cfg.product_voice_style if style is None else style
    out_dir = work_dir / "audio"
    out_dir.mkdir(parents=True, exist_ok=True)
    sem = asyncio.Semaphore(_TTS_CONCURRENCY)

    async def _one(shot: Shot) -> None:
        if shot.audio_path and Path(shot.audio_path).is_file() and shot.audio_duration_ms > 0:
            return  # 断点续跑
        async with sem:
            res = await synthesize_with_fallback(
                text=shot.narration,
                output_path=out_dir / f"shot{shot.index:02d}.mp3",
                voice=voice,
                speed=speed,
                emotion=style,
            )
        shot.audio_path = str(res.audio_path)
        shot.audio_duration_ms = int(res.duration_ms)
        shot.word_timestamps = [asdict(w) for w in res.word_timestamps]
        ledger.add("tts", CostLedger.tts_cost(len(shot.narration)), f"shot{shot.index} 口播")

    await asyncio.gather(*(_one(s) for s in shots))
    total = sum(s.audio_duration_ms for s in shots) / 1000
    log.info("[电商] 口播完成: %d 镜 / %.1fs (voice=%s speed=%.2f)", len(shots), total, voice, speed)
