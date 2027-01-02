"""One paid writing pass for a fictional short. Rendering and saving stay separate."""
from __future__ import annotations

import json

from openai import AsyncOpenAI
from pydantic import BaseModel, Field, ValidationError

from config.settings import get_settings
from core.parsers import parse_json_object
from integrations.llm_client import get_deepseek
from services.accounts.context import current
from services.generation.fakes import is_fake_pipeline_enabled

MODEL = "deepseek-v4-pro"
MAX_TOKENS = 12_288

_LANGUAGE = {
    "zh": "简体中文。用自然的中文口语，按每秒约 4 个汉字留出停顿。",
    "en": "English. Write idiomatic spoken English, about two words per second with room to pause.",
    "ru": "Русский язык. Пишите по-русски, живо и естественно. Ориентир — два слова в секунду с паузами.",
}
# Existing preview footage, independent of the story's actual shot descriptions.
_MEDIA = (
    "window", "cup", "terrace", "pour", "rain_window", "close-up", "night-phone",
    "kettle", "first_snow", "golden_hour", "morning_fog", "old_film", "neon",
)


# Only this client is enabled in the local workbench. Other pipelines stay offline.
_local: tuple[str, AsyncOpenAI] | None = None


def enable_local(workspace: str, key: str) -> None:
    global _local
    key = key.strip()
    _local = (workspace, AsyncOpenAI(api_key=key, base_url="https://api.deepseek.com/v1")) if key else None


def _client() -> AsyncOpenAI | None:
    user = current()
    if is_fake_pipeline_enabled():
        return _local[1] if _local and not user.is_system and user.workspace_id == _local[0] else None
    cfg = get_settings()
    workspaces = {w.strip() for w in cfg.one_click_writer_workspaces.split(",") if w.strip()}
    if user.workspace_id not in workspaces or not cfg.deepseek_api_key.strip():
        return None
    if cfg.deepseek_base_url.rstrip("/") not in ("https://api.deepseek.com", "https://api.deepseek.com/v1"):
        return None
    return get_deepseek()


def enabled() -> bool:
    return _client() is not None


def messages(*, topic: str, locale: str, seconds: float = 0, previous: str = "") -> list[dict[str, str]]:
    brief = {"topic": topic}
    if previous:
        brief["previous"] = previous
    system = f"""你是生活短片编剧。根据 topic 创作一篇独立的原创虚构故事。保留题面给定的关系、事实和限制，不编造真人事迹。
标题、台词、旁白与画面描述全部使用以下语言，即使题目用的是别的语言也一样。{_LANGUAGE[locale]}
时长为{seconds or '自行选择的 30 到 60'}秒。

先想出两种不同的事件，只交更值得拍的一篇。第一幕让人看到谁今天想做什么、哪里不顺。
从人物熟悉的习惯、现实限制里找出一个具体行动，让对方作出自己的回应，带来新的后果。
写喜剧时核对规则始终成立。让最后的动作、声音或一句家常话回应前文，停在观众刚懂的那一刻。
避免突然出现的道具、硬凑反转、空泛独白和结尾说教。
如有 previous，那是上版故事。保持题意，另想核心事件、人物应对和结局，不能只改措辞。

先写好故事，再按自然的动作和语气划分镜头。只交一个 JSON 对象，格式如下
{{"title":"片名","shots":[{{"text":"这一镜的人声原文","visual":"具体可拍的画面","seconds":4,"media":"old_film"}}]}}
text 是字幕与旁白或对白共用的正文，顺序连读要能听懂整篇故事，不要说话人标签、镜号或导演指令。
留白反应镜头可用空字符串。visual 写清谁在哪里做什么，给声音补充信息。
seconds 按口语长度和动作节奏估时。media 仅供本机预览，故事写好后再选最接近的素材，不要迁就素材改故事。
可用 media 值为 {', '.join(_MEDIA)}。"""
    if previous:
        system += "\n另写时不要沿用上版的标志性对白和收尾台词。让新的事件自然产生不同的最后一拍。"
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(brief, ensure_ascii=False)},
    ]


class _Beat(BaseModel):
    text: str = Field(max_length=2000)
    visual: str = Field(pattern=r"\S", max_length=2000)
    seconds: float = Field(gt=0, le=600)
    media: str = ""


class _Story(BaseModel):
    title: str = Field(pattern=r"\S", max_length=120)
    shots: list[_Beat] = Field(min_length=1, max_length=100)


def _draft(story: _Story, ratio: str, seconds: float) -> dict | None:
    # Round cumulative cuts, not individual durations, so the last cut lands on target.
    total = sum(beat.seconds for beat in story.shots)
    elapsed = last = 0
    shots = []
    for beat in story.shots:
        elapsed += beat.seconds
        end = round(elapsed / total * (seconds or total) * 100)
        if not 0 < end - last <= 60_000:
            return None
        shots.append({
            "text": beat.text.strip(), "visual": beat.visual, "seconds": (end - last) / 100,
            "media": beat.media if beat.media in _MEDIA else "old_film",
            "zoom": 1, "hideText": False,
        })
        last = end
    return {"title": story.title, "ratio": ratio, "locked": False, "cover": 0, "shots": shots}


async def write_story(
    *, messages: list[dict[str, str]], ratio: str, seconds: float = 0,
) -> tuple[dict | None, int, int, int]:
    """Keep the provider's usage even if a truncated or malformed reply has no usable draft."""
    client = _client()
    if client is None:
        raise PermissionError("Story writing is disabled for this workspace")
    response = await client.with_options(timeout=150, max_retries=0).chat.completions.create(
        model=MODEL, messages=messages, max_tokens=MAX_TOKENS,
        response_format={"type": "json_object"}, extra_body={"thinking": {"type": "enabled"}},
    )
    usage = getattr(response, "usage", None)
    cached = getattr(usage, "prompt_cache_hit_tokens", None)
    if cached is None:
        cached = getattr(getattr(usage, "prompt_tokens_details", None), "cached_tokens", None) or 0
    counts = (getattr(usage, "prompt_tokens", None), getattr(usage, "completion_tokens", None), cached)
    if any(type(n) is not int or n < 0 for n in counts) or cached > counts[0]:
        raise ValueError("Invalid writer usage")

    draft = None
    if response.choices and response.choices[0].finish_reason == "stop":
        raw = response.choices[0].message.content
        try:
            story = _Story.model_validate(parse_json_object(raw or ""))
        except ValidationError:
            pass
        else:
            draft = _draft(story, ratio, seconds)
    return draft, *counts
