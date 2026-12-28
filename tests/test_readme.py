"""Check README navigation, media and free examples without network access."""

import re
import shlex
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

from services.effects import templates

ROOT = Path(__file__).resolve().parents[1]
LANGUAGES = {
    "README.md": "English",
    "README.zh-CN.md": "简体中文",
    "README.ru.md": "Русский",
}
PAGES_ROOT = "https://myccarl.github.io/ai-shortVideo-pipeline/"
PAGES_MEDIA = PAGES_ROOT + "media/"


@pytest.mark.parametrize("filename", LANGUAGES)
def test_language_navigation(filename):
    """Show the current language in bold and link to both translations."""
    header = (ROOT / filename).read_text(encoding="utf-8").split("</div>", 1)[0]
    for target, label in LANGUAGES.items():
        expected = f"**{label}**" if target == filename else f"[{label}]({target})"
        assert expected in header


def _targets(text):
    # Match inline Markdown links (including linked images) and embedded HTML.
    yield from re.findall(r"\]\(([^)]+)\)", text)
    yield from re.findall(r"""\b(?:src|href)=["']([^"']+)["']""", text)
    for srcset in re.findall(r"""\bsrcset=["']([^"']+)["']""", text):
        for candidate in srcset.split(","):
            yield candidate.strip().split(" ")[0]


@pytest.mark.parametrize("filename", LANGUAGES)
def test_readme_references(filename):
    """Check local files, section links and videos hosted on GitHub Pages."""
    text = (ROOT / filename).read_text(encoding="utf-8")
    text = re.sub(r"^```.*?^```$", "", text, flags=re.MULTILINE | re.DOTALL)
    headings = {
        re.sub(r"[^\w -]", "", heading.lower()).replace(" ", "-")
        for heading in re.findall(r"^#{1,6} (.+)$", text, re.MULTILINE)
    }
    for target in _targets(text):
        # The Pages workflow publishes site/media/ as media/.
        if target.startswith(PAGES_MEDIA):
            target = "site/media/" + target.removeprefix(PAGES_MEDIA)
        url = urlsplit(target)
        if url.scheme or url.netloc:
            continue
        if url.path:
            path = ROOT / unquote(url.path)
            assert path.exists(), f"{filename}: missing local target {target}"
        elif url.fragment:
            assert unquote(url.fragment) in headings, f"{filename}: missing section {target}"


@pytest.mark.parametrize("filename", LANGUAGES)
def test_effect_previews_open_matching_templates(filename):
    """Check that each preview opens its own effect in the demo."""
    text = (ROOT / filename).read_text(encoding="utf-8")
    original = (ROOT / "README.md").read_text(encoding="utf-8")
    previews = {path for path in _targets(original) if path.startswith("docs/media/effects/")}
    assert previews, "Missing effect previews in README.md"
    cells = re.findall(r"<td\b[^>]*>(.*?)</td>", text, re.DOTALL)
    seen = []
    for cell in cells:
        targets = set(_targets(cell))
        for path in targets:
            if not path.startswith("docs/media/effects/"):
                continue
            effect = Path(path).stem
            assert templates.get(effect) is not None, f"Unknown effect: {effect}"
            assert f"sl-vue/src/assets/effects/{effect}.webp" in targets
            assert f"{PAGES_ROOT}demo/#/effects?use={effect}" in targets
            seen.append(path)
    assert sorted(seen) == sorted(previews)


@pytest.mark.parametrize("filename", LANGUAGES)
def test_free_examples_use_fake_mode(filename):
    """Keep runnable offline examples for the web studio and each paid CLI."""
    text = (ROOT / filename).read_text(encoding="utf-8")
    commands = []
    for block in re.findall(r"^```bash\n(.*?)^```", text, re.MULTILINE | re.DOTALL):
        for line in block.replace("\\\n", " ").splitlines():
            commands.append(shlex.split(line, comments=True))

    assert any(cmd[:2] == ["WEB_FAKE_PIPELINE=1", "uvicorn"] for cmd in commands)
    for script in ("smoke_real_e2e.py", "ab_providers.py", "make_ecom_video.py"):
        assert any(
            cmd[:2] == ["python", f"scripts/{script}"] and "--fake" in cmd
            for cmd in commands
        ), f"Missing --fake example for {script}"
