"""Keys stay with the signed-in user (Windows DPAPI or macOS Keychain)."""
from __future__ import annotations

import base64
import ctypes
import json
import logging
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
log = logging.getLogger("desktop")


class MacKeychain:
    """Use the existing generic-password item. Never delete it to replace its value."""

    @staticmethod
    def _query(api, service: str, account: str) -> dict:
        return {api.kSecClass: api.kSecClassGenericPassword, api.kSecAttrService: service,
                api.kSecAttrAccount: account}

    def get_password(self, service: str, account: str) -> str | None:
        import Security as api

        query = self._query(api, service, account)
        status, data = api.SecItemCopyMatching({**query, api.kSecReturnData: True}, None)
        if status == api.errSecItemNotFound:
            return None
        if status:
            raise OSError(status, "Keychain read failed")
        return bytes(data).decode("utf-8")

    def set_password(self, service: str, account: str, value: str) -> None:
        import Security as api

        query = self._query(api, service, account)
        attrs = {api.kSecValueData: value.encode("utf-8")}
        status = api.SecItemUpdate(query, attrs)
        if status == api.errSecItemNotFound:
            status, _ = api.SecItemAdd({**query, **attrs}, None)
        if status:
            raise OSError(status, "Keychain write failed")


def _mac_keychain():
    return MacKeychain() if sys.platform == "darwin" else None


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
        self.unavailable = False
        self.configured = {name: False for name in NAMES}

    def load(self) -> dict[str, str]:
        """Saved keys; an unreadable file (copied from another computer) counts as empty."""
        if self.keychain is not None:
            try:
                raw = self.keychain.get_password(KEYCHAIN_SERVICE, str(self.path.resolve()))
                saved = json.loads(raw) if raw is not None else {}
                if not isinstance(saved, dict) or any(not isinstance(v, str) for v in saved.values()):
                    raise ValueError("Invalid Keychain item")
            except Exception as exc:
                # A denied read must not overwrite existing keys with a partial update.
                self.unavailable = True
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
        if self.unavailable:
            raise OSError("无法读取本机钥匙串")
        if not changes:
            return
        original = self.load()
        keys = original.copy()
        for name, value in changes.items():
            if name not in NAMES:
                raise ValueError(name)
            if value.strip():
                keys[name] = value.strip()
            else:
                keys.pop(name, None)
        if keys == original:
            return
        value = json.dumps(keys)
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
        self._activate(keys)

    def apply(self) -> None:
        """Start in read-only mode if Keychain refuses access. Retry only on request."""
        try:
            keys = self.load()
        except OSError:
            if self.keychain is None:
                raise
            log.warning("Keychain unavailable; studio is read-only")
            self._activate({})
            return
        self.unavailable = False
        self._activate(keys)

    def _activate(self, keys: dict[str, str]) -> None:
        import integrations.llm_client as llm
        from config.settings import get_settings

        for name, field in NAMES.items():
            setattr(get_settings(), field.lower(), keys.get(name, ""))
        self.configured = {name: name in keys for name in NAMES}
        llm._deepseek = llm._glm = None  # these clients hold the key they were made with

    def status(self) -> dict[str, bool]:
        keys = self.load()
        return {name: name in keys for name in NAMES}
