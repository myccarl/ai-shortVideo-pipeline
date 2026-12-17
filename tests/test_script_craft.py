"""Script craft: stock-phrase detection, research and editor fallbacks, the shared output shape."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import layers.L2_creative.script_craft as craft


def _resp(text):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])


class _FakeLLM:
    def __init__(self, reply=None, exc=None):
        self.reply, self.exc, self.calls = reply, exc, []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **kw):
        self.calls.append(kw)
        if self.exc:
            raise self.exc
        return _resp(self.reply)


@pytest.fixture
def real_craft(monkeypatch):
    """conftest stubs research/edit for every test; this module tests the real ones."""
    import importlib

    fresh = importlib.reload(craft)
    monkeypatch.setattr(fresh, "research_topic", fresh.research_topic)
    return fresh


def test_find_cliches_ignores_spaces_and_finds_the_formula():
    text = "你 绝对想不到，99%的人都不知道手冲咖啡的秘密，看到最后"
    assert {"你绝对想不到", "99%的人", "看到最后"} <= set(craft.find_cliches(text))
    assert craft.find_cliches("水温 92 到 96 度，闷蒸 30 秒") == []


def test_writing_rules_forbid_inventing_numbers_and_list_the_phrases():
    assert "不要编" in craft.WRITING_RULES and "你绝对想不到" in craft.WRITING_RULES


def test_annotate_marks_each_draft():
    drafts = json.dumps([{"narration": "你绝对想不到"}, {"narration": "水温92度"}], ensure_ascii=False)
    out = craft._annotate(drafts)
    assert "第1条" in out and "[代码检出的套话] 你绝对想不到" in out and "[代码检出的套话] 无" in out


@pytest.mark.asyncio
async def test_research_failure_returns_empty(real_craft, monkeypatch):
    monkeypatch.setattr(real_craft, "get_deepseek", lambda: _FakeLLM(exc=RuntimeError("down")))
    assert await real_craft.research_topic("手冲咖啡") == ""


@pytest.mark.asyncio
async def test_editor_returns_its_json_array_and_sees_the_facts(real_craft, monkeypatch):
    edited = json.dumps([{"rank": 1, "angle": "a", "narration": "水温92度", "scenes": [], "score": 8}], ensure_ascii=False)
    llm = _FakeLLM(reply=edited)
    monkeypatch.setattr(real_craft, "get_deepseek", lambda: llm)
    out = await real_craft.edit_scripts('[{"narration": "你绝对想不到"}]', "手冲咖啡", facts="水温92-96度")
    assert out == edited
    user = llm.calls[0]["messages"][1]["content"]
    assert "水温92-96度" in user and "你绝对想不到" in user


@pytest.mark.asyncio
@pytest.mark.parametrize("llm", [_FakeLLM(reply="not json"), _FakeLLM(exc=RuntimeError("down"))])
async def test_editor_falls_back_to_the_drafts(real_craft, monkeypatch, llm):
    monkeypatch.setattr(real_craft, "get_deepseek", lambda: llm)
    assert await real_craft.edit_scripts("[draft]", "t") == "[draft]"
