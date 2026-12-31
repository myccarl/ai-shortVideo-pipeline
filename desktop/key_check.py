"""Ask a service whether a key is right, with requests that cost nothing.

Measured on 2026-12-31: all four answer 401 to a wrong key. A right one lists the models
(DeepSeek, GLM), gets past sign-in to a complaint about the missing task id (Kling), or opens
the voice connection, which is closed again before any text is sent.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Literal

import httpx
import websockets

from config.settings import get_settings
from layers.L3_visual.providers.kling3 import TASKS_PATH, _base_url
from layers.L4_audio.voiceover import WS_URL

log = logging.getLogger(__name__)
Verdict = Literal["ok", "wrong", "unknown"]
TIMEOUT_SEC = 12


async def _ask(name: str, key: str) -> Verdict:
    if name == "voice":
        try:
            async with websockets.connect(WS_URL, additional_headers={
                    "X-Api-Key": key, "X-Api-Resource-Id": "seed-tts-2.0"}):
                return "ok"
        except websockets.exceptions.InvalidStatus as exc:
            return "wrong" if exc.response.status_code == 401 else "unknown"
    url = {
        "deepseek": f"{get_settings().deepseek_base_url.rstrip('/')}/models",
        "glm": "https://open.bigmodel.cn/api/paas/v4/models",
        "kling": f"{_base_url()}{TASKS_PATH}",
    }[name]
    async with httpx.AsyncClient(timeout=TIMEOUT_SEC) as client:
        res = await client.get(url, headers={"Authorization": f"Bearer {key}"})
    if res.status_code == 401:
        return "wrong"
    if res.status_code == 200 or (name == "kling" and res.status_code == 400 and res.json().get("code") == 1201):
        return "ok"
    return "unknown"


async def check(name: str, key: str) -> Verdict:
    """Only a clear refusal counts as wrong: no network must not stop anyone from saving."""
    try:
        async with asyncio.timeout(TIMEOUT_SEC):
            verdict = await _ask(name, key)
    except Exception as exc:  # noqa: BLE001
        log.warning("could not check the %s key: %s", name, type(exc).__name__)
        return "unknown"
    log.info("%s key: %s", name, verdict)
    return verdict
