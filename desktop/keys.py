"""The service keys of the desktop app, encrypted for the signed-in Windows user (DPAPI).

The file is useless on another computer or under another Windows account. Keys never go back
to the page: it only learns which ones are filled in.
"""
from __future__ import annotations

import base64
import ctypes
import json
import os
from ctypes import wintypes
from pathlib import Path

NAMES = {
    "deepseek": "DEEPSEEK_API_KEY",
    "glm": "GLM_API_KEY",
    "kling": "KLING_API_KEY",
    "voice": "VOLCENGINE_TTS_ACCESS_TOKEN",
}


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]


def _dpapi(name: str, raw: bytes) -> bytes:
    source = _Blob(len(raw), ctypes.cast(ctypes.create_string_buffer(raw, len(raw)), ctypes.POINTER(ctypes.c_char)))
    out = _Blob()
    # 1 = never show a Windows prompt
    if not getattr(ctypes.windll.crypt32, name)(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(out)):
        raise OSError(f"{name} failed")
    try:
        return ctypes.string_at(out.data, out.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.cast(out.data, ctypes.c_void_p))


class KeyStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> dict[str, str]:
        """Saved keys; an unreadable file (copied from another computer) counts as empty."""
        try:
            raw = _dpapi("CryptUnprotectData", base64.b64decode(self.path.read_bytes()))
            saved = json.loads(raw)
        except (OSError, ValueError):
            return {}
        return {k: str(v) for k, v in saved.items() if k in NAMES and v}

    def save(self, changes: dict[str, str]) -> None:
        """Replace the keys given; an empty value removes that key."""
        keys = self.load()
        for name, value in changes.items():
            if name not in NAMES:
                raise ValueError(name)
            keys[name] = value.strip()
        raw = _dpapi("CryptProtectData", json.dumps({k: v for k, v in keys.items() if v}).encode())
        tmp = self.path.with_suffix(".tmp")
        tmp.write_bytes(base64.b64encode(raw))
        os.replace(tmp, self.path)
        self.apply()

    def apply(self) -> None:
        """Make the running program use the saved keys."""
        import integrations.llm_client as llm
        from config.settings import get_settings

        keys = self.load()
        for name, field in NAMES.items():
            setattr(get_settings(), field.lower(), keys.get(name, ""))
        llm._deepseek = llm._glm = None  # these clients hold the key they were made with

    def status(self) -> dict[str, bool]:
        keys = self.load()
        return {name: name in keys for name in NAMES}
