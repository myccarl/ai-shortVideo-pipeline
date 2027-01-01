"""Mount the built DMG, copy the app like Finder, then exercise it without paid APIs."""
from __future__ import annotations

import base64
import io
import json
import os
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

from scripts.build_macos import DMG, EXECUTABLE, NAME


def check_keychain(resources: Path, work: Path, env: dict[str, str]) -> None:
    # CI only: never create test entries in a user's login keychain.
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    code = """
import sys, uuid, Security
sys.path.insert(0, sys.argv[1])
from desktop.keys import KEYCHAIN_SERVICE, MacKeychain
store = MacKeychain()
account = 'ci-only-' + uuid.uuid4().hex
args = KEYCHAIN_SERVICE, account
assert store.get_password(*args) is None
try:
    store.set_password(*args, 'one')
    assert store.get_password(*args) == 'one'
    store.set_password(*args, 'two')
    assert store.get_password(*args) == 'two'
finally:
    result = Security.SecItemDelete(store._query(Security, *args))
    assert result in (0, Security.errSecItemNotFound)
print('Keychain: isolated add, read, update, reread and cleanup passed')
"""
    subprocess.run([resources / "runtime/bin/python3.11", "-I", "-B", "-c", code, resources / "app"],
                   cwd=work, env=env, check=True, timeout=30)


def check_media(resources: Path, work: Path, env: dict[str, str]) -> None:
    tools = resources / "bin"
    # Render the real portrait ASS style rather than relying on the SRT default font.
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "from pipeline.ecommerce_video.assemble import build_subtitles, Line, ass_filter, _font; "
        "assert _font(40).getname()[0] == 'Noto Sans CJK SC'; "
        "print(ass_filter('clip.ass')); print(build_subtitles([Line('短视频工作台', 100, 900)]))"
    )
    ass = subprocess.check_output([resources / "runtime/bin/python3.11", "-I", "-B", "-X", "utf8",
                                   "-c", code, resources / "app"], cwd=work, env=env)
    filter_spec, ass = ass.split(b"\n", 1)
    assert b"Noto Sans CJK SC" in ass
    (work / "clip.ass").write_bytes(ass)
    rendered = subprocess.run([tools / "ffmpeg", "-hide_banner", "-f", "lavfi", "-i", "color=black:s=540x960:d=1",
                    "-f", "lavfi", "-i", "anullsrc=sample_rate=44100", "-t", "1",
                    "-vf", filter_spec.decode(), "-c:v", "libx264", "-c:a", "aac", "clip.mp4"],
                   cwd=work, env=env, stderr=subprocess.PIPE, text=True)
    print(rendered.stderr[:3500])
    rendered.check_returncode()
    assert "NotoSansCJKsc-Bold" in rendered.stderr
    assert "failed to find any fallback" not in rendered.stderr and "Glyph 0x" not in rendered.stderr
    streams = subprocess.check_output([tools / "ffprobe", "-v", "error", "-show_entries", "stream=codec_name",
                                       "-of", "json", "clip.mp4"], cwd=work, env=env)
    assert {s["codec_name"] for s in json.loads(streams)["streams"]} == {"h264", "aac"}
    # An all-black result indicates a missing subtitle renderer/font.
    frame = subprocess.check_output([tools / "ffmpeg", "-v", "error", "-ss", "0.5", "-i", "clip.mp4", "-frames:v", "1",
                                     "-pix_fmt", "gray", "-f", "rawvideo", "-"], cwd=work, env=env)
    assert sum(pixel > 160 for pixel in frame) > 100, "Missing subtitles"
    print("Bundled FFmpeg: H.264 + AAC, subtitles and probe passed")


def check_render(base: str, opener: urllib.request.OpenerDirector) -> None:
    from PIL import Image, ImageDraw

    endpoint = base + "/api/v1/web/ecom/jobs"
    product = Image.new("RGB", (480, 480), (120, 130, 140))
    ImageDraw.Draw(product).rectangle([160, 80, 320, 460], fill=(15, 15, 18))
    buf = io.BytesIO()
    product.save(buf, format="PNG")
    payload = {"title": "冲锋裤男秋冬加绒直筒休闲裤", "details": "加绒加厚，软壳面料，直筒版型",
               "price": "¥89", "budget_cny": 8, "images": [{
                   "filename": "test.png",
                   "data_base64": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode(),
               }]}
    request = urllib.request.Request(endpoint, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
    with opener.open(request, timeout=30) as response:
        job = json.load(response)
    until = time.monotonic() + 240
    while job["status"] in ("queued", "running") and time.monotonic() < until:
        time.sleep(2)
        with opener.open(endpoint + "/" + job["job_id"], timeout=30) as response:
            job = json.load(response)
    assert job["status"] == "done", (job["status"], job.get("error"), job.get("progress"))
    with opener.open(base + job["download_url"], timeout=30) as response:
        assert b"ftyp" in response.read(32)
    with opener.open(base + job["cover_url"], timeout=30) as response:
        Image.open(io.BytesIO(response.read())).verify()
    print("Test product: simulated providers, local render, MP4 download and cover passed")


def check_app(app: Path, work: Path) -> None:
    subprocess.run(["codesign", "--verify", "--strict", app], check=True)
    data = work / "用户 数据"
    env = dict(PATH="/usr/bin:/bin:/usr/sbin:/sbin", HOME=os.environ["HOME"], SHORT_VIDEO_DATA=str(data),
               WEB_FAKE_PIPELINE="1", LANG="en_US.UTF-8")
    contents = app / "Contents"
    check_media(contents / "Resources", work, env)
    check_keychain(contents / "Resources", work, env)
    child = subprocess.Popen([contents / "MacOS" / EXECUTABLE, "--no-window"], cwd=work, env=env,
                             stdin=subprocess.PIPE)
    try:
        port = data / "port"
        until = time.monotonic() + 90
        while not port.exists() and child.poll() is None and time.monotonic() < until:
            time.sleep(0.25)
        assert port.is_file(), "Studio failed to start"
        base = f"http://127.0.0.1:{int(port.read_text())}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def read(path: str) -> bytes:
            with opener.open(base + path, timeout=10) as response:
                return response.read()

        assert b"/assets/" in read("/ecom")
        assert json.loads(read("/api/v1/desktop/ping"))["app"] == "short-video-studio"
        settings = json.loads(read("/api/v1/desktop/settings"))
        assert settings["fake_mode"] and not settings["keychain_unavailable"]
        assert Path(settings["data_dir"]).samefile(data)
        assert not any(settings["keys"].values())
        if json.loads(read("/api/v1/web/ecom/options"))["fake_mode"] is not True:
            raise RuntimeError("Refusing to submit a test job without fake providers")
        read("/api/v1/web/ecom/jobs")
        read("/api/v1/web/auth/me")
        assert (data / "studio.db").is_file()
        print("Studio: app launcher, UI, local API, Keychain lookup and SQLite passed")
        check_render(base, opener)
    finally:
        child.stdin.close()
        status = child.wait(timeout=30)
        if (data / "app.log").is_file():
            print((data / "app.log").read_text(encoding="utf-8")[-4000:])
    assert status == 0 and not port.exists(), "Studio did not exit cleanly"


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        mount = work / "disk"
        subprocess.run(["hdiutil", "attach", "-nobrowse", "-readonly", "-mountpoint", mount, DMG], check=True)
        try:
            assert (mount / "Applications").readlink() == Path("/Applications")
            installed = work / f"{NAME} Beta.app"
            subprocess.run(["ditto", mount / f"{NAME}.app", installed], check=True)
        finally:
            subprocess.run(["hdiutil", "detach", mount], check=True)
        check_app(installed, work)


if __name__ == "__main__":
    main()
