"""Offline checks for the one-click story writer and its workspace boundary."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from services.accounts.context import SYSTEM, Principal
from services.generation import one_click_writer as writer


@pytest.fixture
def provider(monkeypatch):
    client = Mock()
    client.with_options.return_value = client
    client.chat.completions.create = AsyncMock()
    monkeypatch.setattr(writer, "_local", None)
    monkeypatch.setattr(writer, "get_deepseek", lambda: client)
    monkeypatch.setattr(writer, "current", lambda: SYSTEM)
    monkeypatch.delenv("WEB_FAKE_PIPELINE", raising=False)
    settings = SimpleNamespace(
        one_click_writer_workspaces="studio, default",
        deepseek_api_key="test", deepseek_base_url="https://api.deepseek.com/v1",
    )
    monkeypatch.setattr(writer, "get_settings", lambda: settings)
    return client


def reply(data, *, finish="stop"):
    return SimpleNamespace(
        choices=[SimpleNamespace(finish_reason=finish, message=SimpleNamespace(content=json.dumps(data)))],
        usage=SimpleNamespace(prompt_tokens=120, completion_tokens=301, prompt_cache_hit_tokens=64),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("locale,language,first,last", [
    ("zh", "简体中文", "上车吗？", "等一等。"),
    ("en", "English", "Getting on?", "Wait."),
    ("ru", "Русский", "Едешь?", "Погоди."),
])
async def test_writes_one_story_with_exact_duration(provider, locale, language, first, last):
    request = provider.chat.completions.create
    request.return_value = reply({
        "title": first,
        "shots": [
            {"seconds": 5, "text": first, "visual": first, "media": "night-phone"},
            {"seconds": 1, "text": "", "visual": "…", "media": "../private"},
            {"seconds": 5, "text": last, "visual": last},
        ],
    })
    topic = '末班车，"谁还没到？"'
    prompt = writer.messages(topic=topic, locale=locale, seconds=30, previous="V1")
    assert language in prompt[0]["content"] and "30" in prompt[0]["content"]
    assert "不要沿用上版" in prompt[0]["content"]
    assert json.loads(prompt[1]["content"]) == {"topic": topic, "previous": "V1"}
    draft, *counts = await writer.write_story(messages=prompt, ratio="16:9", seconds=30)
    provider.with_options.assert_called_once_with(timeout=150, max_retries=0)
    request.assert_awaited_once()
    assert request.await_args.kwargs == dict(
        model="deepseek-v4-pro", messages=prompt, max_tokens=12288,
        response_format={"type": "json_object"}, extra_body={"thinking": {"type": "enabled"}},
    )
    assert counts == [120, 301, 64]
    assert draft["title"] == first and draft["ratio"] == "16:9" and not draft["locked"]
    shots = draft["shots"]
    assert [s["text"] for s in shots] == [first, "", last]
    assert [s["seconds"] for s in shots] == [13.64, 2.72, 13.64]
    assert [s["media"] for s in shots] == ["night-phone", "old_film", "old_film"]
    assert shots[1]["visual"] == "…" and shots[1]["text"] == ""


@pytest.mark.asyncio
async def test_smart_timing_and_uncached_usage(provider):
    prompt = writer.messages(topic="First idea", locale="en")
    assert "不要沿用上版" not in prompt[0]["content"]
    assert json.loads(prompt[1]["content"]) == {"topic": "First idea"}
    response = reply({"title": "Night", "shots": [{"text": "Hello.", "visual": "Door opens.", "seconds": 4.25}]})
    del response.usage.prompt_cache_hit_tokens
    provider.chat.completions.create.return_value = response
    draft, *counts = await writer.write_story(messages=prompt, ratio="9:16")
    assert counts == [120, 301, 0]
    assert draft["shots"][0]["seconds"] == 4.25


@pytest.mark.asyncio
@pytest.mark.parametrize("seconds,valid", [(34.43, True), (600.01, False)])
async def test_retimed_shot_must_fit_the_editor(provider, seconds, valid):
    provider.chat.completions.create.return_value = reply({
        "title": "A", "shots": [{"text": "Hi", "visual": "Smile", "seconds": 5}],
    })
    draft, *counts = await writer.write_story(messages=[], ratio="1:1", seconds=seconds)
    assert counts == [120, 301, 64]
    if valid:
        assert draft["shots"][0]["seconds"] == seconds
    else:
        assert draft is None


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [
    reply({"title": "Cut", "shots": [{"text": "Hi", "visual": "Wave", "seconds": 1}]}, finish="length"),
    reply({"title": "No shots"}),
    reply({"title": "No visual", "shots": [{"text": "Hi", "seconds": 3}]}),
    reply("Unavailable"),
])
async def test_no_draft_on_invalid_response_but_keep_usage(provider, response):
    provider.chat.completions.create.return_value = response
    assert await writer.write_story(messages=[], ratio="9:16") == (None, 120, 301, 64)
    provider.chat.completions.create.assert_awaited_once()


@pytest.mark.asyncio
async def test_missing_usage_or_timeout_never_retries(provider):
    request = provider.chat.completions.create
    request.side_effect = [SimpleNamespace(usage=None), TimeoutError()]
    with pytest.raises(ValueError):
        await writer.write_story(messages=[], ratio="9:16")
    with pytest.raises(TimeoutError):
        await writer.write_story(messages=[], ratio="9:16")
    assert request.await_count == 2


def test_workspace_and_official_endpoint_only(provider):
    cfg = writer.get_settings()
    assert writer.enabled()
    cfg.one_click_writer_workspaces = "studio, default-2"
    assert not writer.enabled()
    cfg.one_click_writer_workspaces = "default"
    cfg.deepseek_base_url = "https://api.deepseek.com.example.org"
    assert not writer.enabled()
    cfg.deepseek_base_url = "https://api.deepseek.com/"
    assert writer.enabled()
    cfg.deepseek_api_key = " "
    assert not writer.enabled()


@pytest.mark.asyncio
async def test_local_client_is_only_for_the_signed_in_workspace(monkeypatch, provider):
    monkeypatch.setenv("WEB_FAKE_PIPELINE", "1")
    principal = SYSTEM
    monkeypatch.setattr(writer, "current", lambda: principal)
    local = Mock()
    local.with_options.return_value = local
    local.chat.completions.create = AsyncMock(return_value=reply({}))
    make_client = Mock(return_value=local)
    monkeypatch.setattr(writer, "AsyncOpenAI", make_client)
    assert not writer.enabled()
    writer.enable_local("default", " example ")
    make_client.assert_called_once_with(api_key="example", base_url="https://api.deepseek.com/v1")
    assert not writer.enabled()
    principal = Principal(workspace_id="other", user_id="u")
    with pytest.raises(PermissionError):
        await writer.write_story(messages=[], ratio="9:16")
    principal = Principal(workspace_id="default", user_id="u")
    assert writer.enabled()
    await writer.write_story(messages=[], ratio="9:16")
    local.chat.completions.create.assert_awaited_once()
    provider.chat.completions.create.assert_not_awaited()
    writer.enable_local("default", "")
    assert not writer.enabled()
