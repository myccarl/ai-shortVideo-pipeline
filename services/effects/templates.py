"""Effect templates (config/effect_templates.yaml): a named look with the prompt that makes it."""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml

PATH = Path(__file__).resolve().parents[2] / "config" / "effect_templates.yaml"


@dataclass(frozen=True)
class EffectTemplate:
    id: str
    category: str
    title: str
    hint: str
    prompt: str
    two_images: bool = False  # starts on one picture and ends on another
    camera: dict | None = field(default=None, hash=False)

    def public(self) -> dict:
        return {"id": self.id, "category": self.category, "title": self.title, "hint": self.hint,
                "two_images": self.two_images}


@lru_cache(maxsize=1)
def _load() -> tuple[list[dict], dict[str, EffectTemplate]]:
    data = yaml.safe_load(PATH.read_text(encoding="utf-8"))
    return data["categories"], {t["id"]: EffectTemplate(**t) for t in data["templates"]}


def categories() -> list[dict]:
    return _load()[0]


def listing() -> list[EffectTemplate]:
    return list(_load()[1].values())


def get(template_id: str) -> EffectTemplate | None:
    return _load()[1].get(template_id)
