"""响指旅行. Five scenes share a portrait. Edits are costed by generation unit."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from layers.L3_visual.providers import kling3

SCENES = [
    ("房间", 0, 4500, "先想想晚饭，打响指。", "a warm softly lit room at dusk"),
    ("江边火锅", 4500, 11000, "热气挡住江景，再打一个响指。", "Chongqing riverside night market, bubbling hot pot, steam away from face"),
    ("山顶云海", 11000, 20000, "看见老鹰，想再低一点点。", "mountain summit above clouds at sunrise, distant eagle in sky"),
    ("海底", 20000, 24000, "闭嘴鼓腮，憋气。两次水下响指，留白四秒。", "clear underwater reef, fish, bubbles, hair floating, lips closed, puffed cheeks"),
    ("湿着回家", 24000, 30000, "浑身湿透，抬眼决定点外卖。", "the original warm room exactly as @img1, same person soaking wet, hair dripping"),
]
LINES = [
    (0, 280, 1800, "I could go for hot pot.", "我想吃火锅了。"),
    (0, 2160, 3940, "Somewhere by the river, maybe?", "要不，去江边吃？"),
    (1, 4810, 6060, "Oh, nice.", "嗯，不错。"),
    (1, 6580, 8880, "Can’t see the river for all this steam.", "热气这么大，江都看不见了。"),
    (1, 9540, 10810, "Maybe a better view?", "能换个视野好点的地方吗？"),
    (2, 11180, 12770, "Now that’s a view.", "这视野可真好。"),
    (2, 13190, 15430, "Hang on. Is that an eagle?", "等等，那是只鹰吗？"),
    (2, 16000, 17350, "Why’s it circling?", "它怎么一直在盘旋？"),
    (2, 17790, 19270, "Okay, a little lower.", "好吧，再低一点点。"),
    (4, 25200, 26810, "I said a little.", "我说的是「一点点」。"),
    (4, 27380, 29590, "Right. Takeaway it is.", "算了，还是点外卖吧。"),
]
RUSSIAN = (
    "Хочу хого.", "Может, у реки?", "О, класс!", "Из-за пара реку не видно.",
    "А вид получше?", "Вот это вид!", "Погоди, это орёл?", "Чего он кружит?",
    "Ладно, чуть пониже.", "Я же сказал, чуть-чуть.", "Ладно, закажу доставку.",
)
Voice = Literal["en", "ru", "zh"]
CaptionMode = Literal["both", "en", "ru", "zh", "en_ru", "ru_en", "ru_zh", "zh_ru", "zh_en", "off"]
ACCENT = {
    "en": "modern standard Southern British English, London, non-rhotic",
    "ru": "native Russian, standard Moscow pronunciation, natural conversational Russian stress",
    "zh": "native Mandarin Chinese, standard Putonghua with natural conversational tones",
}
SCRIPT = {"en": "[a-zA-Z]", "ru": "[А-Яа-яЁё]", "zh": "[一-鿿]"}
TRIAL_TIMES = [(0, 1720), (1910, 4340), (4650, 6830), (9580, 11600)]


def caption_languages(mode):
    if mode == "off":
        return []
    return ["en", "zh"] if mode == "both" else mode.split("_")


LENGTH = {"trial": 12, "A": 11, "B": 19}
REFS = {"trial": [0, 1, 2, 3, 4], "A": [0, 1], "B": [2, 3, 4, 0]}
INDEX = {"trial": [0, 2, 4, 8, 9], "A": list(range(5)), "B": list(range(5, 11))}
VOICE = ("Photorealistic vertical comedy vlog. ONE seated on-camera performer. Lock identity to first frame "
         "and references across every snap match cut. Identical face, eyebrows, hair, skin, black crew neck T-shirt, "
         "oak desk, body proportions, eye-level tripod framing. Face unobstructed, nearly frontal and sharp. "
         "Subtle gestures, natural blinks, right hand snaps screen left by shoulder. "
         "One close-mic youthful male voice, 24, {accent}. Speak ONLY in this language, with natural articulation. Never translate. "
         "warm mid-low pitch, relaxed dry wit. Same timbre and distance. Precise visible lip sync for EVERY word. "
         "Say only quoted dialogue, verbatim once in order. Quiet ambience under clear speech. Audible finger snaps. "
         "No music, voice-over, text, captions, graphics or other speakers. ")


class Line(BaseModel):
    en: str = Field(min_length=1, max_length=65)
    ru: str = Field(default="", max_length=65)
    zh: str = Field(min_length=1, max_length=28)
    start: int = Field(ge=0, le=30000)
    end: int = Field(gt=0, le=30000)
    advance: int = Field(default=0, ge=-180, le=180)

    @field_validator("en", "zh", "ru")
    @classmethod
    def single(cls, v, info):
        if info.field_name == "ru" and not v.strip():
            return ""
        if not v.strip() or any(ord(c) < 32 for c in v) or any(c in v for c in '"@“”'):
            raise ValueError("单行台词不可留空或包含双引号、@")
        return v.strip()


def defaults():
    return [dict(en=en, zh=zh, ru=ru, start=a, end=b, advance=0)
            for (_, a, b, en, zh), ru in zip(LINES, RUSSIAN, strict=True)]


def upgrade(lines):
    # Only supply the stock Russian translation for unchanged legacy dialogue.
    for line, original in zip(lines, defaults(), strict=True):
        if "ru" not in line:
            line["ru"] = original["ru"] if all(line[k] == original[k] for k in ("en", "zh")) else ""


def check(lines, voice="en", mode="both"):
    needed = {voice, *caption_languages(mode)}
    prev = 0
    for i, (line, (scene, start, end, *_)) in enumerate(zip(lines, LINES, strict=True)):
        _, lo, hi, *_ = SCENES[scene]
        if not max(prev, lo) <= line["start"] <= line["end"] - 300 <= hi - 300:
            raise ValueError(f"第 {i+1} 句需在本场内，至少 0.3 秒，不能重叠")
        prev = line["end"]
        for lang in needed:
            if not re.search(SCRIPT[lang], line[lang]):
                raise ValueError(f"第 {i+1} 句缺少所选语言的台词或字幕，请检查。")
        text = line[voice]
        if voice == "zh":
            if len(re.findall(SCRIPT["zh"], text)) > round((end-start)*.0085):
                raise ValueError(f"第 {i+1} 句口播过长，请缩短。")
        elif len(text.split()) > round((end-start)*.0042) or len(text) > round((end-start)*.024):
            raise ValueError(f"第 {i+1} 句口播过长，请缩短。")


def speech(lines, part, voice="en"):
    words = [lines[i][voice] for i in INDEX[part]]
    if part == "trial":
        return [words[0], (" " if voice != "zh" else "").join(words[1:3]), *words[3:]]
    return words


def trial_lines(lines):
    scripts = {lang: speech(lines, "trial", lang) for lang in ACCENT}
    return [dict(start=a, end=b, **{lang: script[i] for lang, script in scripts.items()})
            for i, (a, b) in enumerate(TRIAL_TIMES)]


def prompt(lines, part, voice="en"):
    q = ['“' + w + '”' for w in speech(lines, part, voice)]
    if part == "trial":
        if any(len(t.split()) > n or len(t) > n * (3 if voice == "zh" else 6)
               for t, n in zip(q, (7, 9, 8, 7))):
            raise ValueError("试片四句过长，请精简台词或改选完整版")
        body = (f"0-1.85s Warm room {q[0]} snap. 1.85-4.45s Riverside hot pot @ref_1 {q[1]} snap. "
                f"4.45-7s Steam to mountain clouds @ref_2 eagle above {q[2]} snap. "
                f"7-9.4s Underwater @ref_3 SILENT lips shut cheeks puffed bubbles muffled snap. "
                f"9.4-12s Back home wet @ref_4 {q[3]} wry smile.")
    elif part == "A":
        body = (f"0-4.5s Warm room. Casually {q[0]} brief pause, eyebrow rises {q[1]} snap at 4.4s. "
                f"4.5-11s Match to @ref_1 Chongqing riverside hot pot. Smile {q[2]} steam hides city, "
                f"not face. Lean slightly {q[3]} at 9s ask {q[4]} snap at 10.7s. Steam fills edges.")
    else:
        body = (f"0-9s Mountain summit at sunrise, clouds roll past. Impressed {q[0]} eagle banks overhead. "
                f"Look up {q[1]} nervously {q[2]} at 6.8s {q[3]} snap at 8.85s. "
                "9-13s Underwater @ref_1 SILENT lips shut cheeks puffed, fish bubbles. Two muffled snaps. "
                f"13-19s Home @ref_2 wet dripping hair. Glance down then at us. At 13.7s {q[4]} "
                f"at 16.3s {q[5]} wry smile. @ref_3 only anchors identity and original room.")
    return VOICE.format(accent=ACCENT[voice]) + body


def payload(folder: Path, state: dict, unit: str):
    refs = state["refs"]
    if unit in LENGTH:
        first, *rest = [str(folder / refs[i]) for i in REFS[unit]]
        body, n = kling3.build_kling40_flash_payload(
            image_path=first, prompt=prompt(state["lines"], unit, state["voice"]), duration_sec=LENGTH[unit],
            aspect_ratio="9:16", ref_image_paths=rest, ref_note="Same performer throughout {ids}.")
        if n != len(rest) or len(body["contents"][0]["text"]) > 2500:
            raise ValueError("请核对参考图和台词长度")
        return kling3.KLING40_FLASH_PATH, body
    i = int(unit[-1])
    pictures = [refs[0], "source.jpg"] if i else ["source.jpg"]
    instruction = ("Use @img1 as the exact shot, pose, desk, wardrobe and face. @img2 is the same person's original "
                   "facial reference. Change only surroundings and physical effects. " if i else
                   "Use @img1 as exact facial reference. Preserve age, identity, hair, features and skin without retouching. ")
    text = (instruction + "One photorealistic single shot, waist up, centered front view in a black crew neck T-shirt "
            "seated behind an oak desk, eye-level camera. Right hand near shoulder poised to snap, left arm resting. "
            "Clear visible lips, sharp eyes, no text, no other people. Scene: " + SCENES[i][4])
    return kling3.KLING_IMAGE40_PATH, kling3.build_compose_payload(text, [str(folder / p) for p in pictures], "9:16")
