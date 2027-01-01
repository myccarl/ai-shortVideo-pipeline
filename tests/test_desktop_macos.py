"""Platform seams of the Mac package, without accessing the developer's Keychain."""
import io
import sys
import threading
from unittest.mock import Mock

import pytest

from desktop import keys, main


def test_mac_subtitle_font_does_not_require_windows_fonts(monkeypatch):
    from layers.L5_postprod import captions

    monkeypatch.setattr(captions.sys, "platform", "darwin")
    assert captions._detect_ass_font() == "PingFang SC"


def test_mac_keychain_updates_only_selected_keys(tmp_path, monkeypatch):
    records = {}
    keychain = Mock()
    keychain.get_password.side_effect = lambda name, account: records.get((name, account))
    keychain.set_password.side_effect = lambda name, account, value: records.update({(name, account): value})
    monkeypatch.setattr(keys, "_mac_keychain", lambda: keychain)
    monkeypatch.setattr(keys.KeyStore, "apply", lambda self: None)
    store = keys.KeyStore(tmp_path / "keys.dat")
    store.save({"glm": "first", "kling": "second"})
    store.save({"glm": ""})
    assert keys.KeyStore(store.path).load() == {"kling": "second"}
    assert not any(tmp_path.iterdir())
    assert not keys.KeyStore(tmp_path / "other" / "keys.dat").load()


def test_mac_denied_read_never_overwrites_other_keys(tmp_path, monkeypatch):
    keychain = Mock()
    keychain.get_password.side_effect = RuntimeError("locked")
    monkeypatch.setattr(keys, "_mac_keychain", lambda: keychain)
    store = keys.KeyStore(tmp_path / "keys.dat")
    with pytest.raises(OSError):
        store.save({"glm": "replacement"})
    keychain.set_password.assert_not_called()
    assert not store.path.exists()


def test_single_instance_lock_released_on_exit(tmp_path):
    path = tmp_path / "app.lock"
    with path.open("a+b") as other:
        with path.open("a+b") as first:
            main._lock(first)
            with pytest.raises(OSError):
                main._lock(other)
        main._lock(other)


@pytest.mark.parametrize("commands", ["open\nquit\nopen\n", "open\n"])
def test_launcher_quit_or_eof_requests_graceful_exit(monkeypatch, commands):
    monkeypatch.setattr(sys, "stdin", io.StringIO(commands))
    event = threading.Event()
    window = Mock()
    main._mac_commands(window, event)
    window.open.assert_called_once_with()
    assert event.is_set()
