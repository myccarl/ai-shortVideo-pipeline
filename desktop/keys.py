"""Keys stay with the signed-in user (Windows DPAPI or macOS Keychain)."""
from __future__ import annotations

import base64
import ctypes
import json
import os
import sys
from ctypes import wintypes
from pathlib import Path

NAMES = {
    "deepseek": "DEEPSEEK_API_KEY",
    "glm": "GLM_API_KEY",
    "kling": "KLING_API_KEY",
    "voice": "VOLCENGINE_TTS_ACCESS_TOKEN",
}
KEYCHAIN_SERVICE = "io.github.myccarl.ShortVideoStudio"


def _mac_keychain():
    if sys.platform == "darwin":
        # Explicit backend: never let a fallback store write a plaintext file.
        from keyring.backends.macOS import Keyring
        return Keyring()
    return None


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
        self.keychain = _mac_keychain()

    def load(self) -> dict[str, str]:
        """Saved keys; an unreadable file (copied from another computer) counts as empty."""
        if self.keychain is not None:
            try:
                raw = self.keychain.get_password(KEYCHAIN_SERVICE, str(self.path.resolve()))
                saved = json.loads(raw or "{}")
            except Exception as exc:
                # A denied read must not overwrite existing keys with a partial update.
                raise OSError("无法读取本机钥匙串") from exc
        else:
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
        value = json.dumps({k: v for k, v in keys.items() if v})
        if self.keychain is not None:
            try:
                self.keychain.set_password(KEYCHAIN_SERVICE, str(self.path.resolve()), value)
            except Exception as exc:
                raise OSError("无法保存到本机钥匙串") from exc
        else:
            raw = _dpapi("CryptProtectData", value.encode())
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
