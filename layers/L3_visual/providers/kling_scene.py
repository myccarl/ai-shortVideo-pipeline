"""Pure Kling 3.0 scene request builder. No credentials, transport or fallback."""
from __future__ import annotations

import base64
import hashlib
import io
import re

from PIL import Image

from layers.L3_visual.providers.base import ProviderSpecError
from layers.L3_visual.scene_contract import SceneInput

# Use the recommended limit (2500), counting the shot syntax and separators too.
PROMPT_LIMIT = 2500
_RESERVED = re.compile(r"[;；\x00-\x1f\x7f-\x9f\u2028\u2029]|\bshot\s+\d+\s*,", re.I)


def _check_frame(scene: SceneInput, frame: bytes) -> None:
    if not frame or len(frame) > 50_000_000:
        raise ProviderSpecError("首帧为空或超过 50 MB")
    if hashlib.sha256(frame).hexdigest() != scene.first_frame.sha256:
        raise ProviderSpecError("首帧内容与候选版本不符，请重新选择")
    try:
        with Image.open(io.BytesIO(frame), formats=("PNG", "JPEG")) as image:
            w, h = image.size
            a, b = map(int, scene.settings.aspect_ratio.split(":"))
            if min(w, h) < 300 or w * b != h * a:
                raise ProviderSpecError("首帧短边须至少 300 像素且与场景画幅一致")
            image.load()
    except (OSError, Image.DecompressionBombError) as exc:
        raise ProviderSpecError("首帧须为有效的 PNG 或 JPEG") from exc


def encode_shots(shots) -> str:
    parts = []
    for n, shot in enumerate(shots, 1):
        if not shot.visual.strip() or _RESERVED.search(shot.visual):
            raise ProviderSpecError(f"第 {n} 镜画面提示为空或含分镜保留符，请修正或改用逐镜")
        parts.append(f"shot {n}, {shot.seconds}, {shot.visual};")
    text = " ".join(parts)
    if len(text) > PROMPT_LIMIT:
        raise ProviderSpecError(f"分镜提示组合后超过 {PROMPT_LIMIT} 字符，请拆场")
    return text


def build_scene_payload(scene: SceneInput, frame: bytes) -> dict:
    # Revalidate even snapshots constructed with model_copy(update=...) outside the contract.
    scene = SceneInput.model_validate(scene)
    text = encode_shots(scene.shots)
    _check_frame(scene, frame)
    return {
        "contents": [
            {"type": "prompt", "text": text},
            {"type": "first_frame", "url": base64.b64encode(frame).decode("ascii")},
        ],
        "settings": {
            "resolution": scene.settings.resolution,
            "duration": scene.duration,
            "audio": scene.settings.audio,
            "multi_shot": True,
        },
        "options": {"watermark_info": {"enabled": False}},
    }
