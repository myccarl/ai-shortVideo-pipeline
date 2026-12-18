"""Per-shot camera settings picked on the canvas: shot size, angle / composition, camera move.

They are kept apart from the shot's own prompts (``clip["shot_params"]``) and turned into
prompt words only when an image or video is made, so editing the description or adding a
"user revision" never loses them. Prompt words work with every backend; the camera move is
also passed as ``camera_control`` for the backends that read it (most newer ones do not).
"""

from __future__ import annotations

from typing import Any

# key → list of (value, label shown in the UI, prompt words)
_SIZE = [
    ("wide", "远景", "extreme wide shot, subject small in a large environment"),
    ("full", "全景", "full shot, the whole subject in frame"),
    ("medium", "中景", "medium shot"),
    ("close", "近景", "close-up shot"),
    ("detail", "特写", "extreme close-up, macro detail, texture clearly visible"),
]
_ANGLE = [
    ("eye", "平视", "eye-level angle"),
    ("high", "俯拍", "high angle, looking down at the subject"),
    ("low", "仰拍", "low angle, looking up at the subject"),
    ("top", "顶拍平铺", "top-down flat lay view"),
    ("center", "居中对称", "centered symmetrical composition"),
    ("thirds", "三分构图", "rule-of-thirds composition"),
]
# value → (label, prompt words, camera_control type or None)
_MOVE = [
    ("static", "固定", "static camera, locked-off shot", "static"),
    ("push_in", "推近", "slow push-in toward the subject", "push_in"),
    ("pull_out", "拉远", "slow pull-out revealing the surroundings", "pull_out"),
    ("pan_left", "左摇", "camera pans slowly to the left", "pan_left"),
    ("pan_right", "右摇", "camera pans slowly to the right", "pan_right"),
    ("orbit", "环绕", "slow orbit around the subject", "orbit"),
    ("follow", "跟拍", "smooth tracking shot following the subject", None),
]

_CAMERA_CONFIG = {
    "static": {"horizontal": 0, "vertical": 0, "zoom": 0},
    "push_in": {"horizontal": 0, "vertical": 0, "zoom": 3},
    "pull_out": {"horizontal": 0, "vertical": 0, "zoom": -3},
    "pan_left": {"horizontal": -3, "vertical": 0, "zoom": 0},
    "pan_right": {"horizontal": 3, "vertical": 0, "zoom": 0},
    "orbit": {"horizontal": 3, "vertical": 0, "zoom": 0},
}

_TABLE: dict[str, dict[str, str]] = {
    "size": {v: words for v, _label, words in _SIZE},
    "angle": {v: words for v, _label, words in _ANGLE},
    "move": {v: words for v, _label, words, _cam in _MOVE},
}
_LABELS: dict[str, list[tuple[str, str]]] = {
    "size": [(v, label) for v, label, _w in _SIZE],
    "angle": [(v, label) for v, label, _w in _ANGLE],
    "move": [(v, label) for v, label, _w, _c in _MOVE],
}
_CAMERA_TYPE = {v: cam for v, _label, _w, cam in _MOVE}


def options() -> dict[str, list[dict[str, str]]]:
    """Choices for the UI (``value`` is what gets saved, ``label`` what people read)."""
    return {key: [{"value": v, "label": label} for v, label in items] for key, items in _LABELS.items()}


def validate(params: dict[str, Any] | None) -> dict[str, str]:
    """Clean settings from a request: empty values are dropped, unknown ones are refused."""
    out: dict[str, str] = {}
    for key, value in (params or {}).items():
        if key not in _TABLE:
            raise ValueError(f"不认识的镜头参数：{key}")
        value = str(value or "").strip()
        if not value:
            continue
        if value not in _TABLE[key]:
            raise ValueError(f"镜头参数 {key} 没有「{value}」这个选项")
        out[key] = value
    return out


def labels(params: dict[str, Any] | None) -> list[str]:
    """Chinese labels of the settings in use, in a fixed order (for messages)."""
    out = []
    for key in ("size", "angle", "move"):
        value = (params or {}).get(key)
        label = dict(_LABELS[key]).get(str(value or ""))
        if label:
            out.append(label)
    return out


def _join(prompt: str, words: list[str]) -> str:
    words = [w for w in words if w]
    if not words:
        return prompt
    return f"{prompt}, {', '.join(words)}" if prompt else ", ".join(words)


def image_prompt(clip: dict[str, Any], base: str | None = None) -> str:
    """The shot's image prompt with its size and angle words added."""
    params = clip.get("shot_params") or {}
    prompt = str(clip.get("image_prompt") or "") if base is None else base
    return _join(prompt, [_TABLE[k].get(str(params.get(k) or ""), "") for k in ("size", "angle")])


def video_prompt(clip: dict[str, Any]) -> str:
    """The shot's video prompt with its size, angle and camera-move words added."""
    params = clip.get("shot_params") or {}
    prompt = str(clip.get("kling_prompt") or "")
    return _join(prompt, [_TABLE[k].get(str(params.get(k) or ""), "") for k in ("size", "angle", "move")])


def camera_control(clip: dict[str, Any]) -> dict | None:
    """``camera_control`` for backends that read it: the picked move wins over the planner's."""
    move = str((clip.get("shot_params") or {}).get("move") or "")
    if not move:
        return clip.get("camera_control")
    cam = _CAMERA_TYPE.get(move)
    if cam is None:
        return None  # e.g. follow: no matching camera_control, the prompt words carry it
    return {"type": cam, "config": dict(_CAMERA_CONFIG[cam])}
