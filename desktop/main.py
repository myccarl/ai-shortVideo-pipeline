"""Start the desktop app: one local server, one window, no console.

Films, jobs and spending live in the data folder. Keys use DPAPI or macOS Keychain.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from logging.handlers import RotatingFileHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PORT = 47615  # fixed when free: the page's own settings are kept per address
IDLE_EXIT_SEC = 30 * 60
MAC_OPEN_TIMEOUT = 10
log = logging.getLogger("desktop")


def data_dir() -> Path:
    return Path(os.environ.get("SHORT_VIDEO_DATA") or Path.home() / "短视频工作台")


def _call(port: int, path: str, method: str = "GET") -> dict:
    # never through the system proxy
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/v1/desktop/{path}", method=method)
    # Wait for the running Mac instance to report the outcome of /usr/bin/open.
    with opener.open(req, timeout=MAC_OPEN_TIMEOUT + 2 if sys.platform == "darwin" else 3) as res:
        return json.load(res)


def show_running(data: Path) -> bool:
    """Another copy holds the lock: ask it to bring up a window."""
    for _ in range(60):
        try:
            result = _call(int((data / "port").read_text()), "open", "POST")
            return result.get("ok") is True
        except TimeoutError:
            # The first process may already be opening the browser. Don't repeat the POST.
            return False
        except (OSError, ValueError):
            time.sleep(0.5)
    return False


def listen() -> socket.socket:
    for port in (PORT, 0):
        sock = socket.socket()
        try:
            sock.bind(("127.0.0.1", port))
            return sock
        except OSError:
            sock.close()
    raise RuntimeError("没有可用的本机端口")


def _browser() -> str | None:
    for name in ("msedge.exe", "chrome.exe"):
        for env in ("ProgramFiles(x86)", "ProgramFiles", "LocalAppData"):
            vendor = "Microsoft/Edge" if name == "msedge.exe" else "Google/Chrome"
            path = Path(os.environ.get(env, "")) / vendor / "Application" / name
            if os.environ.get(env) and path.is_file():
                return str(path)
    return shutil.which("msedge") or shutil.which("chrome")


class Windows:
    """The app's window: Edge (or Chrome) without tabs and address bar, with its own profile."""

    def __init__(self, url: str, profile: Path) -> None:
        self.url, self.profile = url, profile
        self.procs: list[subprocess.Popen] = []
        self.tracked = False

    def open(self) -> None:
        if sys.platform == "darwin":
            subprocess.run(["/usr/bin/open", self.url], check=True, timeout=MAC_OPEN_TIMEOUT)
        elif exe := _browser():
            self.procs.append(subprocess.Popen([
                exe, f"--app={self.url}", f"--user-data-dir={self.profile}", "--window-size=1360,900",
                "--no-first-run", "--no-default-browser-check", "--disable-background-mode"]))
            self.tracked = True
        else:
            webbrowser.open(self.url)

    def closed(self) -> bool:
        self.procs = [p for p in self.procs if p.poll() is None]
        return self.tracked and not self.procs


def working() -> bool:
    from services.ecom import web_jobs

    return any(not task.done() for task in [*web_jobs._TASKS.values(), *web_jobs._CARD_TASKS.values()])


def _lock(lock) -> None:
    if sys.platform == "win32":
        import msvcrt
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _open_window(window: Windows) -> bool:
    try:
        window.open()
        return True
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("Browser launch failed (%s); open %s manually", type(exc).__name__, window.url)
        return False


def _mac_commands(window: Windows, quitting: threading.Event) -> None:
    """The launcher owns stdin. EOF (including a crashed launcher) also requests exit."""
    try:
        for command in sys.stdin:
            if command.strip() == "quit":
                break
            if command.strip() == "open":
                _open_window(window)
    finally:
        quitting.set()


def prepare(data: Path) -> None:
    """Settings the rest of the program reads, before it is imported."""
    os.environ["PATH"] = str(ROOT.parent / "bin") + os.pathsep + os.environ.get("PATH", "")
    os.environ.update(OUTPUT_DIR=str(data / "output"), DATA_DIR=str(data / "data"),
                      LANGFUSE_ENABLED="false", CLIP_CONSISTENCY_ENABLED="false")
    os.environ.pop("WEB_ACCESS_TOKEN", None)  # this server only listens on 127.0.0.1
    os.chdir(data)


def run(data: Path) -> None:
    import uvicorn

    from config.settings import get_settings
    from desktop.keys import KeyStore
    from desktop.local_db import use_sqlite
    from desktop.server import create_app
    from services.generation.fakes import install_fake_pipeline

    get_settings().ensure_dirs()
    store = KeyStore(data / "keys.dat")
    store.apply()
    install_fake_pipeline()  # only with WEB_FAKE_PIPELINE, for tests
    engine = use_sqlite(data / "studio.db")
    sock = listen()
    port = sock.getsockname()[1]
    window = Windows(f"http://127.0.0.1:{port}/", data / "window")
    app = create_app(ROOT / "web", data, port, lambda: _open_window(window), store=store)
    server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False,
                                           timeout_graceful_shutdown=3))

    def watch() -> None:
        while not server.started:
            time.sleep(0.05)
        (data / "port").write_text(str(port))
        log.info("listening on %d", port)
        managed = "--mac-launcher" in sys.argv
        quitting = threading.Event()
        if managed:
            threading.Thread(target=_mac_commands, args=(window, quitting), daemon=True).start()
        if "--no-window" not in sys.argv:
            _open_window(window)
        print("ready", flush=True)  # the launcher takes its "opening" note away
        while not server.should_exit:
            time.sleep(1)
            idle = not managed and not window.tracked and time.monotonic() - app.state.last_seen > IDLE_EXIT_SEC
            # a film being made is already paid for: finish it even without a window
            if (window.closed() or idle or quitting.is_set()) and not working():
                log.info("window closed")
                server.should_exit = True

    threading.Thread(target=watch, daemon=True).start()
    try:
        server.run(sockets=[sock])
    finally:
        (data / "port").unlink(missing_ok=True)
        engine.dispose()


def main() -> int:
    data = data_dir()
    data.mkdir(parents=True, exist_ok=True)
    with open(data / "app.lock", "a+b") as lock:
        lock.seek(0)
        try:
            _lock(lock)
        except OSError:
            return 0 if show_running(data) else 1
        (data / "port").unlink(missing_ok=True)
        handler = RotatingFileHandler(data / "app.log", maxBytes=5_000_000, backupCount=2, encoding="utf-8")
        logging.basicConfig(level=logging.INFO, handlers=[handler],
                            format="%(asctime)s %(levelname)s %(name)s: %(message)s")
        logging.getLogger("httpx").setLevel(logging.WARNING)
        try:
            prepare(data)
            run(data)
        except Exception:
            log.exception("could not run")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
