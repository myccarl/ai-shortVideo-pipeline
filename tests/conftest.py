"""Shared pytest configuration (custom markers)."""
from __future__ import annotations


def pytest_configure(config) -> None:
    config.addinivalue_line(
        "markers",
        "pg: tests requiring a real PostgreSQL instance (set DATABASE_URL)",
    )


import socket as _socket

import pytest as _pytest

PUBLIC_TEST_IP = "93.184.216.34"


@_pytest.fixture(autouse=True)
def _no_real_casting(monkeypatch):
    """Per-video casting calls DeepSeek and Kling; tests get "no person needed" unless they patch it."""
    from services.generation import casting

    async def _none(theme, script):
        return casting.CastDecision(needs_person=False)

    monkeypatch.setattr(casting, "design_cast", _none)


@_pytest.fixture(autouse=True)
def _no_real_script_craft(monkeypatch):
    """Research and the editor pass call DeepSeek; tests get no research and drafts unchanged."""
    from layers.L2_creative import script_craft

    async def _no_research(theme):
        return ""

    async def _as_is(scripts_text, theme, facts=""):
        return scripts_text

    monkeypatch.setattr(script_craft, "research_topic", _no_research)
    monkeypatch.setattr(script_craft, "edit_scripts", _as_is)


@_pytest.fixture(autouse=True)
def _no_real_narration_timing(monkeypatch):
    """Measuring narration synthesizes speech; tests plan from the estimate unless they patch it."""
    from layers.L4_audio import narration_timing

    async def _none(texts, voice, **kw):
        return None

    monkeypatch.setattr(narration_timing, "measure_clip_narrations", _none)


@_pytest.fixture(autouse=True)
def _hermetic_download_dns(monkeypatch):
    """Provider downloads check where a host resolves; answer that without the real network.

    Only the safe-download resolver is replaced (not socket.getaddrinfo), so tests that
    talk to a real local service still resolve normally. A test can override it with
    ``fake_download_dns``.
    """
    from layers.L3_visual.providers import safe_download

    def _resolve(host, port):
        return [(_socket.AF_INET, _socket.SOCK_STREAM, 6, "", (PUBLIC_TEST_IP, port))]

    monkeypatch.setattr(safe_download, "_resolve", _resolve)


@_pytest.fixture
def fake_download_dns(monkeypatch):
    """Return a setter: fake_download_dns({"host": "10.0.0.5"}, default="198.18.0.42")."""
    from layers.L3_visual.providers import safe_download

    def _set(mapping=None, default=PUBLIC_TEST_IP):
        def _resolve(host, port):
            addr = (mapping or {}).get(host, default)
            return [(_socket.AF_INET, _socket.SOCK_STREAM, 6, "", (addr, port))]

        monkeypatch.setattr(safe_download, "_resolve", _resolve)

    return _set


@_pytest.fixture(autouse=True)
def _fresh_generation_queue():
    """Each test starts with an empty generation queue (it is process-wide, and a test that
    collects background tasks without running them would leave its reservations behind)."""
    from services.generation import gate

    gate._queue.__init__()
    yield
    gate._queue.__init__()
