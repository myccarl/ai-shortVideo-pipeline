"""Measure how long each clip's narration really takes, before the video is planned.

Clip lengths used to come from a character count at 7.5 characters a second, but the voices
actually speak at about 4.8 (92 characters took 19 s), so every video came out about half as
long as its voiceover and the end was padded. Synthesizing each clip's line first (cheap and
fast) gives the real length, so each clip can be sized to its own narration.
"""
from __future__ import annotations

import asyncio
import logging
import os
import tempfile

log = logging.getLogger(__name__)

# Fallback rate when measuring fails: what the default voices were measured at (2026-12-16).
MEASURED_CHARS_PER_SEC: float = 4.8


async def measure_clip_narrations(texts: list[str], voice: str, *, concurrency: int = 3) -> list[float] | None:
    """Seconds of speech per text (0 for an empty one), or None if any line cannot be synthesized,
    in which case the caller should fall back to an estimate."""
    import layers.L4_audio.voiceover as voiceover_mod

    sem = asyncio.Semaphore(max(1, concurrency))
    with tempfile.TemporaryDirectory(prefix="narration_timing_") as tmp:

        async def one(i: int, text: str) -> float:
            text = (text or "").strip()
            if not text:
                return 0.0
            async with sem:
                res = await voiceover_mod.synthesize(
                    text=text, output_path=os.path.join(tmp, f"{i}.mp3"), voice=voice, with_timestamps=False
                )
            return max(0.0, float(getattr(res, "duration_ms", 0) or 0) / 1000.0)

        try:
            out = await asyncio.gather(*(one(i, t) for i, t in enumerate(texts)))
        except Exception as exc:  # noqa: BLE001 - planning falls back to the estimate
            log.warning("[时长规划] 预合成旁白失败，改用字数估算: %s", exc)
            return None
    if any(t.strip() for t in texts) and not any(out):
        return None
    log.info("[时长规划] 实测旁白时长: %s", [round(x, 2) for x in out])
    return list(out)
