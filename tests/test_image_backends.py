"""Optional text-to-image backends register themselves; text_to_image only asks the registry."""
from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from layers.L3_visual.providers import image_backends
from layers.L3_visual.providers.base import ImageResult

ROOT = Path(__file__).resolve().parent.parent


def test_every_existing_backend_is_discovered_with_its_aliases():
    assert image_backends.available_names() == ["aiapi_network", "atlara", "atlascloud", "hopbase", "imagineart", "kling_image3", "openrouter", "pixelrouter", "uberllm", "wanyou"]
    for alias, name in {
        "atlas": "atlascloud",
        "atlas_cloud": "atlascloud",
        "uber-llm": "uberllm",
        "openrouter_ai": "openrouter",
        "lxmone.xyz": "wanyou",
        "imagine_art": "imagineart",
        " Atlara ": "atlara",
    }.items():
        assert image_backends.get_image_backend(alias).name == name


@pytest.mark.parametrize("name", ["kling", "", None, "KLING", "unknown-backend"])
def test_kling_and_unknown_names_use_the_builtin_path(name):
    assert image_backends.get_image_backend(name) is None


def test_text_to_image_has_no_per_backend_code():
    """Adding a backend must not need an edit to text_to_image.py (the old merge-conflict spot)."""
    src = (ROOT / "layers/L3_visual/text_to_image.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    imported = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
    }
    for name in image_backends.available_names():
        assert f"layers.L3_visual.providers.{name}" not in imported
        assert f"is_{name}_provider" not in src


def test_duplicate_names_are_refused(monkeypatch):
    a = image_backends.ImageBackend(name="dup", module="x.a")
    b = image_backends.ImageBackend(name="other", module="x.b", aliases=("dup",))

    class _Info:
        def __init__(self, name):
            self.name = name

    mods = {"x_a": SimpleNamespace(IMAGE_BACKEND=a), "x_b": SimpleNamespace(IMAGE_BACKEND=b)}
    monkeypatch.setattr(image_backends.pkgutil, "iter_modules", lambda path: [_Info("x_a"), _Info("x_b")])
    monkeypatch.setattr(image_backends.importlib, "import_module", lambda n: mods[n.rsplit(".", 1)[1]])
    with pytest.raises(ValueError, match="claimed by both"):
        image_backends._discover()


def test_backend_may_not_take_the_kling_name(monkeypatch):
    bad = image_backends.ImageBackend(name="kling", module="x.bad")

    class _Info:
        name = "bad"

    monkeypatch.setattr(image_backends.pkgutil, "iter_modules", lambda path: [_Info()])
    monkeypatch.setattr(image_backends.importlib, "import_module", lambda n: SimpleNamespace(IMAGE_BACKEND=bad))
    with pytest.raises(ValueError, match="built-in"):
        image_backends._discover()


@pytest.mark.asyncio
async def test_generate_image_dispatches_through_registry_with_default_model(monkeypatch, tmp_path):
    import layers.L3_visual.text_to_image as t2i

    seen = {}

    async def fake(**kw):
        seen.update(kw)
        return ImageResult(url=kw["output_path"], local_path=kw["output_path"], model=kw["model"])

    monkeypatch.setattr("layers.L3_visual.providers.atlara.text_to_image", fake)
    monkeypatch.setattr(
        t2i,
        "get_settings",
        lambda: SimpleNamespace(
            visual_image_provider="atlara",
            atlara_image_model="flux-default",
            kling_image_model="kling-v1-5",
            clip_consistency_enabled=False,
        ),
    )
    out = tmp_path / "f.png"
    await t2i.generate_image("a cat", str(out), negative_prompt="blurry", aspect_ratio="16:9", positive_suffix="sharp")
    assert seen == {
        "prompt": "a cat",
        "output_path": str(out),
        "negative_prompt": "blurry",
        "aspect_ratio": "16:9",
        "model": "flux-default",
        "character_ref_path": None,
        "positive_suffix": "sharp",
    }

    await t2i.generate_image("a cat", str(out), model="explicit-model")
    assert seen["model"] == "explicit-model"
