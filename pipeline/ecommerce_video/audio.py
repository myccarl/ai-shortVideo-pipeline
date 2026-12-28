"""逐镜头口播：每镜单独合成，拿到精确时长后再决定画面长度，保证音画对齐。"""
from __future__ import annotations

import asyncio
import hashlib
import logging
from dataclasses import asdict
from pathlib import Path

from config.settings import get_settings
from layers.L4_audio.voiceover import DEFAULT_VOICE, build_audio_params, synthesize
from pipeline.ecommerce_video.receipt import digest

# 电商新管线：不走 Whisper 兜底（本机版本不兼容且每段要 50s+），没时间戳时按字数在实测时长内分配
synthesize_with_fallback = synthesize
from pipeline.ecommerce_video.cost import CostLedger
from pipeline.ecommerce_video.models import Shot

log = logging.getLogger(__name__)

_TTS_CONCURRENCY = 2


async def synthesize_shots(shots: list[Shot], work_dir: Path, ledger: CostLedger,
                           voice: str = "", speed: float | None = None, style: str | None = None) -> None:
    """为每个镜头合成口播，回填 audio_path / audio_duration_ms / word_timestamps。"""
    cfg = get_settings()
    voice = voice or cfg.product_voice or DEFAULT_VOICE
    speed = cfg.product_voice_speed if speed is None else speed
    style = cfg.product_voice_style if style is None else style
    out_dir = work_dir / "audio"
    out_dir.mkdir(parents=True, exist_ok=True)
    sem = asyncio.Semaphore(_TTS_CONCURRENCY)

    async def _one(shot: Shot) -> None:
        text_sha = hashlib.sha256(shot.narration.encode()).hexdigest()
        if shot.audio_path and Path(shot.audio_path).is_file() and shot.audio_duration_ms > 0:
            record = shot.voice_receipt
            audio_sha = digest(shot.audio_path)
            if record and (record.get("audio_sha256") != audio_sha
                           or record.get("text_sha256", text_sha) != text_sha):
                raise ValueError(f"镜头 {shot.index} 的口播或干声已变化，请核对后再续跑")
            # An old dry track alone cannot prove either its voice or the words spoken.
            shot.voice_receipt = {**record, "source": "reused", "audio_sha256": audio_sha}
            if not shot.word_timestamps:
                shot.word_timestamps = estimate_word_timestamps(shot.narration, shot.audio_duration_ms)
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
        rate = build_audio_params(speed=speed).get("speech_rate", 0)
        shot.voice_receipt = {
            "source": "synthesized", "voice": voice, "voice_type": res.voice_type,
            "speed": (100 + rate) / 100, "style": (style or "").strip(),
            "audio_sha256": digest(shot.audio_path), "text_sha256": text_sha,
        }
        shot.word_timestamps = [asdict(w) for w in res.word_timestamps] or estimate_word_timestamps(
            shot.narration, shot.audio_duration_ms
        )
        ledger.add("tts", CostLedger.tts_cost(len(shot.narration)), f"shot{shot.index} 口播")

    await asyncio.gather(*(_one(s) for s in shots))
    total = sum(s.audio_duration_ms for s in shots) / 1000
    log.info("[电商] 口播完成: %d 镜 / %.1fs (voice=%s speed=%.2f)", len(shots), total, voice, speed)


_PUNCT = set("，。！？、；：,.!?;:… ")


def estimate_word_timestamps(text: str, duration_ms: int, lead_ms: int = 80, tail_ms: int = 120) -> list[dict]:
    """TTS 没给字级时间戳时的兜底：在实测音频时长内按字分配（标点给半个字的停顿），保证字幕跟着口播走。"""
    chars = [c for c in text if not c.isspace()]
    if not chars or duration_ms <= 0:
        return []
    weights = [0.5 if c in _PUNCT else 1.0 for c in chars]
    span = max(duration_ms - lead_ms - tail_ms, 200)
    unit = span / sum(weights)
    out, t = [], float(lead_ms)
    for c, w in zip(chars, weights):
        start, t = t, t + w * unit
        if c not in _PUNCT:
            out.append({"word": c, "start_ms": int(start), "end_ms": int(t)})
    return out
