"""Shared safe download used by every third-party L3 backend."""
from __future__ import annotations

import httpx
import pytest

from layers.L3_visual.providers import safe_download as sd
from tests.http_fakes import mp4_bytes, png_bytes


def _client(routes: dict[str, httpx.Response], seen: list[httpx.Request]) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        resp = routes.get(str(request.url))
        if resp is None:
            return httpx.Response(404)
        return resp

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_downloads_video_atomically(tmp_path):
    seen: list[httpx.Request] = []
    body = mp4_bytes(b"x" * 100_000)
    async with _client({"https://cdn.example.com/v.mp4": httpx.Response(200, content=body)}, seen) as c:
        n = await sd.safe_download("https://cdn.example.com/v.mp4", tmp_path / "v.mp4", kind="video", client=c)
    assert n == len(body)
    assert (tmp_path / "v.mp4").read_bytes() == body
    assert not (tmp_path / "v.mp4.part").exists()


@pytest.mark.parametrize(
    "url",
    [
        "http://cdn.example.com/v.mp4",
        "file:///etc/passwd",
        "https://user:pass@cdn.example.com/v.mp4",
        "https://localhost/v.mp4",
        "https://printer.local/v.mp4",
        "https://intranet/v.mp4",
        "https://127.0.0.1/v.mp4",
        "https://10.0.0.5/v.mp4",
        "https://169.254.169.254/latest/meta-data",
        "https://[::1]/v.mp4",
        "https://198.18.0.42/v.mp4",  # a literal fake-IP address is never fine
    ],
)
def test_check_url_refuses_unsafe_links(url):
    with pytest.raises(sd.UnsafeDownloadError):
        sd.check_url(url)


@pytest.mark.parametrize("resolved", ["10.0.0.5", "127.0.0.1", "169.254.169.254", "192.168.1.2", "100.64.0.1"])
def test_check_url_refuses_names_resolving_to_private_addresses(fake_download_dns, resolved):
    fake_download_dns({"cdn.example.com": resolved})
    with pytest.raises(sd.UnsafeDownloadError, match="non-global"):
        sd.check_url("https://cdn.example.com/v.mp4")


def test_fake_ip_proxy_resolution_allowed_by_default_and_switchable(fake_download_dns):
    fake_download_dns(default="198.18.0.42")
    sd.check_url("https://cdn.example.com/v.mp4")
    sd.check_url("https://cdn.example.com/v.mp4", allow_fake_ip_dns=True)
    with pytest.raises(sd.UnsafeDownloadError, match="non-global"):
        sd.check_url("https://cdn.example.com/v.mp4", allow_fake_ip_dns=False)


def test_allowlist_matches_on_dot_boundary():
    sd.check_url("https://files.letsfliq.com/x", allowed_hosts=["letsfliq.com"])
    sd.check_url("https://letsfliq.com/x", allowed_hosts=["letsfliq.com"])
    for bad in ("https://letsfliq.com.evil.example/x", "https://evilletsfliq.com/x"):
        with pytest.raises(sd.UnsafeDownloadError, match="白名单"):
            sd.check_url(bad, allowed_hosts=["letsfliq.com"])


@pytest.mark.asyncio
async def test_redirects_are_checked_each_hop_and_key_only_goes_where_allowed(tmp_path):
    seen: list[httpx.Request] = []
    routes = {
        "https://api.example.com/v1/videos/1/content": httpx.Response(
            302, headers={"location": "https://cdn.example.com/signed/v.mp4"}
        ),
        "https://cdn.example.com/signed/v.mp4": httpx.Response(200, content=mp4_bytes(b"ok")),
    }

    def auth(url: str):
        return {"Authorization": "Bearer k"} if url.startswith("https://api.example.com/v1/") else None

    async with _client(routes, seen) as c:
        await sd.safe_download(
            "https://api.example.com/v1/videos/1/content", tmp_path / "v.mp4", kind="video", client=c, auth_headers=auth
        )
    assert seen[0].headers.get("authorization") == "Bearer k"
    assert "authorization" not in seen[1].headers


@pytest.mark.asyncio
async def test_redirect_to_private_address_is_refused_before_fetching(tmp_path):
    seen: list[httpx.Request] = []
    routes = {
        "https://cdn.example.com/v.mp4": httpx.Response(302, headers={"location": "https://169.254.169.254/x"}),
    }
    async with _client(routes, seen) as c:
        with pytest.raises(sd.UnsafeDownloadError, match="non-global"):
            await sd.safe_download("https://cdn.example.com/v.mp4", tmp_path / "v.mp4", client=c)
    assert [str(r.url) for r in seen] == ["https://cdn.example.com/v.mp4"]
    assert not (tmp_path / "v.mp4").exists()


@pytest.mark.asyncio
async def test_too_many_redirects(tmp_path):
    seen: list[httpx.Request] = []
    routes = {"https://cdn.example.com/a": httpx.Response(302, headers={"location": "/a"})}
    async with _client(routes, seen) as c:
        with pytest.raises(sd.UnsafeDownloadError, match="跳转次数过多"):
            await sd.safe_download("https://cdn.example.com/a", tmp_path / "v.mp4", client=c, max_redirects=2)
    assert len(seen) == 3


@pytest.mark.asyncio
async def test_size_limit_declared_and_actual(tmp_path):
    seen: list[httpx.Request] = []
    body = mp4_bytes(b"\x00" * 5000)
    async with _client({"https://cdn.example.com/v.mp4": httpx.Response(200, content=body)}, seen) as c:
        with pytest.raises(sd.UnsafeDownloadError, match="上限"):
            await sd.safe_download("https://cdn.example.com/v.mp4", tmp_path / "v.mp4", client=c, max_bytes=1000)
    assert not (tmp_path / "v.mp4").exists()
    assert not (tmp_path / "v.mp4.part").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind,body,ctype,match",
    [
        ("video", b"<html>error page</html>", "application/octet-stream", "MP4"),
        ("video", mp4_bytes(), "text/html; charset=utf-8", "content-type"),
        ("image", b"<html>error</html>", "image/png", "图片"),
        ("image", png_bytes(), "application/json", "content-type"),
    ],
)
async def test_refuses_wrong_body_and_leaves_no_file(tmp_path, kind, body, ctype, match):
    seen: list[httpx.Request] = []
    route = {"https://cdn.example.com/f": httpx.Response(200, content=body, headers={"content-type": ctype})}
    async with _client(route, seen) as c:
        with pytest.raises(sd.UnsafeDownloadError, match=match):
            await sd.safe_download("https://cdn.example.com/f", tmp_path / "f", kind=kind, client=c)
    assert not (tmp_path / "f").exists()
    assert not (tmp_path / "f.part").exists()


@pytest.mark.parametrize(
    "head",
    [png_bytes(), b"\xff\xd8\xff\xe0JFIF", b"GIF89a....", b"RIFF\x00\x00\x00\x00WEBPVP8 "],
)
def test_image_signatures(head):
    assert sd.looks_like_image(head)


@pytest.mark.asyncio
async def test_http_error_raises_and_leaves_no_file(tmp_path):
    seen: list[httpx.Request] = []
    async with _client({"https://cdn.example.com/v.mp4": httpx.Response(503)}, seen) as c:
        with pytest.raises(httpx.HTTPStatusError):
            await sd.safe_download("https://cdn.example.com/v.mp4", tmp_path / "v.mp4", client=c)
    assert not (tmp_path / "v.mp4").exists()
