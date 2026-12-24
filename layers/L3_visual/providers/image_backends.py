"""Registry of optional text-to-image backends (everything except the built-in Kling path).

A backend module in ``layers/L3_visual/providers/`` declares itself with one line at the
bottom of its own file::

    IMAGE_BACKEND = ImageBackend(
        name="atlara",
        module=__name__,
        model_setting="atlara_image_model",
        aliases=("atlara_ai",),
    )

and is picked when ``VISUAL_IMAGE_PROVIDER`` is its name or one of its aliases. Nothing
else needs editing: ``text_to_image.generate_image`` asks this registry, so two backends
added in parallel never touch the same lines.

The backend function is looked up on its module at call time (``module.text_to_image`` by
default), so tests can monkeypatch the provider module as usual. It is called with
``prompt, output_path, negative_prompt, aspect_ratio, model, character_ref_path,
positive_suffix`` and returns an ``ImageResult``.
"""
from __future__ import annotations

import importlib
import logging
import pkgutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

# Names handled by text_to_image.py itself, not by a registered backend.
BUILTIN_NAMES = frozenset({"", "kling"})


@dataclass(frozen=True)
class ImageBackend:
    name: str
    module: str
    model_setting: str = ""
    aliases: tuple[str, ...] = field(default_factory=tuple)
    function: str = "text_to_image"
    # Whether, with these settings, the reference image is really edited rather than ignored.
    edits: Callable[[Any], bool] = lambda cfg: False
    # How many pictures one image can be composed from (0 = not supported). Such a backend's module
    # has ``compose_image(prompt, output_path, ref_image_paths, aspect_ratio)``, and its prompt calls
    # the pictures @img1, @img2, ... in order.
    max_refs: Callable[[Any], int] = lambda cfg: 0
    compose_cny: Callable[[Any], float] = lambda cfg: float(cfg.image_cost_cny)

    def names(self) -> set[str]:
        return {self.name.strip().lower(), *(a.strip().lower() for a in self.aliases)}

    def resolve(self) -> Callable[..., Awaitable[Any]]:
        return getattr(importlib.import_module(self.module), self.function)

    def default_model(self, cfg: Any) -> str:
        return str(getattr(cfg, self.model_setting, "") or "") if self.model_setting else ""


_BACKENDS: dict[str, ImageBackend] | None = None


def _discover() -> dict[str, ImageBackend]:
    from layers.L3_visual import providers as package

    found: dict[str, ImageBackend] = {}
    for info in sorted(pkgutil.iter_modules(package.__path__), key=lambda i: i.name):
        if info.name.startswith("_"):
            continue
        module_name = f"{package.__name__}.{info.name}"
        try:
            module = importlib.import_module(module_name)
        except Exception as exc:  # noqa: BLE001 - one broken optional backend must not stop the rest
            log.warning("[文生图] 跳过无法导入的后端模块 %s: %s", module_name, exc)
            continue
        backend = getattr(module, "IMAGE_BACKEND", None)
        if not isinstance(backend, ImageBackend):
            continue
        for key in backend.names():
            if key in BUILTIN_NAMES:
                raise ValueError(f"image backend {backend.name!r} may not claim the built-in name {key!r}")
            other = found.get(key)
            if other is not None and other is not backend:
                raise ValueError(f"image backend name {key!r} is claimed by both {other.module} and {backend.module}")
            found[key] = backend
    return found


def backends() -> dict[str, ImageBackend]:
    """Every registered name and alias, mapped to its backend."""
    global _BACKENDS
    if _BACKENDS is None:
        _BACKENDS = _discover()
    return _BACKENDS


def get_image_backend(name: str | None) -> ImageBackend | None:
    """The backend for ``name``; None for the built-in Kling path (or an unknown name)."""
    key = str(name or "").strip().lower()
    if key in BUILTIN_NAMES:
        return None
    backend = backends().get(key)
    if backend is None:
        log.warning("[文生图] 未知的 VISUAL_IMAGE_PROVIDER=%r，按可灵处理（可选：kling, %s）", name, ", ".join(available_names()))
    return backend


def available_names() -> list[str]:
    return sorted({b.name for b in backends().values()})
