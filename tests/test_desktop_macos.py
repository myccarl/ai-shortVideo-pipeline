"""Platform seams of the Mac package, without accessing the developer's Keychain."""
import io
import subprocess
import sys
import threading
from unittest.mock import Mock, call

import pytest

from desktop import keys, main


def test_mac_subtitle_font_does_not_require_system_fonts(tmp_path, monkeypatch):
    from layers.L5_postprod import captions

    font = tmp_path / "测试 App" / "CJK.otf"
    monkeypatch.setattr(captions, "BUNDLED_CJK", font)
    assert captions.ass_filter("a.ass") == "ass=a.ass"
    font.parent.mkdir()
    font.touch()
    assert captions._detect_ass_font() == "Noto Sans CJK SC"
    assert captions._detect_pillow_font_path() == str(font)
    assert captions.ass_filter("a.ass").startswith("ass=a.ass:fontsdir=")


def test_mac_keychain_updates_only_selected_keys(tmp_path, monkeypatch):
    records = {}
    keychain = Mock()
    keychain.get_password.side_effect = lambda name, account: records.get((name, account))
    keychain.set_password.side_effect = lambda name, account, value: records.update({(name, account): value})
    monkeypatch.setattr(keys, "_mac_keychain", lambda: keychain)
    monkeypatch.setattr(keys.KeyStore, "_activate", lambda self, values: None)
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


def test_keychain_update_never_deletes_or_replaces_on_error(monkeypatch):
    api = Mock(errSecItemNotFound=-25300)
    monkeypatch.setitem(sys.modules, "Security", api)
    chain = keys.MacKeychain()
    api.SecItemUpdate.return_value = -128  # denied
    with pytest.raises(OSError):
        chain.set_password("service", "account", "value")
    api.SecItemDelete.assert_not_called()
    api.SecItemAdd.assert_not_called()
    api.SecItemUpdate.return_value = 0
    chain.set_password("service", "account", "value")
    api.SecItemAdd.assert_not_called()
    api.SecItemUpdate.return_value = api.errSecItemNotFound
    api.SecItemAdd.return_value = (0, None)
    chain.set_password("service", "account", "value")
    api.SecItemAdd.assert_called_once()
    assert api.SecItemAdd.call_args.args[0][api.kSecValueData] == b"value"
    api.SecItemDelete.assert_not_called()


@pytest.mark.parametrize("raw", ["", "[]", "null", '{"glm":false}'])
def test_invalid_item_is_not_an_empty_keychain(tmp_path, monkeypatch, raw):
    keychain = Mock()
    keychain.get_password.return_value = raw
    monkeypatch.setattr(keys, "_mac_keychain", lambda: keychain)
    store = keys.KeyStore(tmp_path / "keys.dat")
    with pytest.raises(OSError):
        store.save({"glm": "new"})
    assert store.unavailable
    keychain.set_password.assert_not_called()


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


@pytest.mark.parametrize("error", [OSError("unavailable"), subprocess.CalledProcessError(1, "open"),
                                   subprocess.TimeoutExpired("open", 10)])
def test_browser_error_does_not_end_watcher_or_consume_quit(monkeypatch, error):
    quitting = threading.Event()
    window = Mock(url="http://127.0.0.1:47615/")
    window.open.side_effect = [error, error, None]
    assert not main._open_window(window)  # first launch

    def commands():
        yield "open\n"  # failed reopen
        assert not quitting.is_set()
        yield "open\n"
        assert not quitting.is_set()
        yield "quit\n"

    monkeypatch.setattr(sys, "stdin", commands())
    main._mac_commands(window, quitting)
    assert window.open.call_args_list == [call(), call(), call()]
    assert quitting.is_set()


@pytest.mark.parametrize("ok", [False, True])
def test_second_launch_reports_actual_browser_result_without_repeating_request(tmp_path, monkeypatch, ok):
    (tmp_path / "port").write_text("47615")
    request = Mock(return_value={"ok": ok})
    monkeypatch.setattr(main, "_call", request)
    assert main.show_running(tmp_path) is ok
    request.assert_called_once_with(47615, "open", "POST")


def test_second_launch_does_not_spawn_more_windows_on_timeout(tmp_path, monkeypatch):
    (tmp_path / "port").write_text("47615")
    request = Mock(side_effect=TimeoutError)
    monkeypatch.setattr(main, "_call", request)
    monkeypatch.setattr(main.time, "sleep", Mock())
    assert not main.show_running(tmp_path)
    request.assert_called_once_with(47615, "open", "POST")
