"""Facts captured by the renderer. Never reconstruct old voice settings from today's defaults."""
from __future__ import annotations

import hashlib
from pathlib import Path

from pipeline.ecommerce_video.guidance import Mode, action_text


def digest(path: str | Path) -> str:
    with Path(path).open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def overlay_copy(*, first: bool, hook_title: str, shot_type: str, onscreen_text: str,
                 price: str, price_note: str, cta_text: str, mode: Mode = "commerce") -> dict:
    """Single source for the PNG, its receipt and explicitly labelled legacy estimates."""
    title = hook_title if first else ""
    tail = shot_type == "cta"
    return {
        "title": title,
        "sticker": onscreen_text if not title and not tail else "",
        "price": price if tail else "",
        "note": price_note if tail and price else "",
        "cta": action_text(mode, cta_text, overlay=True) if tail and cta_text else "",
    }


def price_label(labels: dict) -> str:
    return f"{labels['note']} {labels['price']}".strip()
