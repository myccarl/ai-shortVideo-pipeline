"""Offline checks for links and media in the top-level READMEs."""

import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[1]
LANGUAGES = {
    "README.md": "English",
    "README.zh-CN.md": "简体中文",
    "README.ru.md": "Русский",
}
PAGES_MEDIA = "https://myccarl.github.io/ai-shortVideo-pipeline/media/"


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
