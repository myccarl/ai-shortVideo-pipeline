"""Safe download of provider results (images and videos) for every L3 backend.

Every third-party backend gets its result as a link from the provider's response, so the
link is untrusted input. This module is the one place that fetches such links:

* https only, no user:password@ in the URL, no local names (localhost, *.local ...);
* literal IPs and resolved addresses must be public (no 10.x, 127.x, 169.254.x metadata ...);
  a local proxy in fake-IP mode (every name resolves into 198.18.0.0/15) is tolerated, see
  ``download_allow_fake_ip_dns``;
* optional host allowlist (suffix match on a dot boundary);
* redirects are followed by hand and every hop is checked again;
* the API key is only sent where the caller's ``auth_headers(url)`` says so, per hop;
* streamed with a size limit (declared Content-Length and actual bytes);
* HTML/JSON error pages are refused, and the body must start like the expected kind
  (MP4 ``ftyp`` box, or a PNG/JPEG/WebP/GIF signature);
* written to ``<output>.part`` and renamed, so a failure never leaves a file that looks done.

New backends should call :func:`safe_download` instead of writing their own download.
"""
from __future__ import annotations

import ipaddress
import os
import socket
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Literal
from urllib.parse import urljoin, urlsplit

import httpx

from config.settings import get_settings

Kind = Literal["video", "image", "any"]

REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
LOCAL_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa", ".localdomain")
# Local proxies in fake-IP mode (Clash, sing-box, Surge ...) answer every DNS query with an
# address from this range and route the connection to the real host themselves.
FAKE_IP_NETWORK = ipaddress.ip_network("198.18.0.0/15")

DEFAULT_MAX_BYTES: dict[str, int] = {
    "video": 512 * 1024 * 1024,
    "image": 32 * 1024 * 1024,
    "any": 512 * 1024 * 1024,
}
_CHUNK = 1 << 16


class UnsafeDownloadError(RuntimeError):
    """The link or the downloaded body was refused; nothing was written to the output path."""


def _resolve(host: str, port: int) -> list:
    """Name resolution, in one place so tests can answer it without the real network."""
    return socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)


def _default_allow_fake_ip_dns() -> bool:
    return bool(getattr(get_settings(), "download_allow_fake_ip_dns", True))


def _host_allowed(host: str, allowed_hosts: Iterable[str]) -> bool:
    for raw in allowed_hosts:
        h = str(raw or "").strip().lower().lstrip(".")
        if h and (host == h or host.endswith("." + h)):
            return True
    return False


def check_url(
    url: str,
    *,
    allowed_hosts: Iterable[str] | None = None,
    allow_fake_ip_dns: bool | None = None,
) -> None:
    """Raise UnsafeDownloadError unless ``url`` is a clean https link to a public host."""
    try:
        parts = urlsplit(url or "")
        hostname = parts.hostname
        port = parts.port or 443
    except ValueError as exc:
        raise UnsafeDownloadError(f"拒绝下载格式错误的链接：{str(url)[:80]}") from exc
    if parts.scheme.lower() != "https" or not hostname:
        raise UnsafeDownloadError(f"拒绝下载非 https 链接：{str(url)[:80]}")
    if parts.username or parts.password:
        raise UnsafeDownloadError("拒绝下载带用户名/密码的链接")
    host = hostname.lower().rstrip(".")
    if allowed_hosts is not None and not _host_allowed(host, allowed_hosts):
        raise UnsafeDownloadError(f"拒绝下载白名单以外的域名：{host}")

    try:
        literal = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        literal = None
    if literal is not None:
        # A literal address is taken at face value: 198.18.x.x typed into a link is refused.
        if not literal.is_global:
            raise UnsafeDownloadError(f"拒绝下载内网/本机地址（non-global）：{host}")
        return
    if host == "localhost" or "." not in host or host.endswith(LOCAL_SUFFIXES):
        raise UnsafeDownloadError(f"拒绝下载本地主机名（non-global）：{host}")

    if allow_fake_ip_dns is None:
        allow_fake_ip_dns = _default_allow_fake_ip_dns()
    try:
        infos = _resolve(host, port)
    except socket.gaierror:
        return  # unresolvable here: the request itself will fail, nothing to protect
    for info in infos:
        addr = str(info[4][0]).split("%", 1)[0]
        try:
            resolved = ipaddress.ip_address(addr)
        except ValueError:
            continue
        if resolved.is_global:
            continue
        if allow_fake_ip_dns and resolved.version == 4 and resolved in FAKE_IP_NETWORK:
            continue
        raise UnsafeDownloadError(f"拒绝下载解析到内网/本机地址（non-global）的域名：{host}")


def looks_like_mp4(head: bytes) -> bool:
    return len(head) >= 8 and head[4:8] == b"ftyp"


def looks_like_image(head: bytes) -> bool:
    return (
        head.startswith(b"\x89PNG\r\n\x1a\n")
        or head.startswith(b"\xff\xd8\xff")
        or head.startswith((b"GIF87a", b"GIF89a"))
        or (head[:4] == b"RIFF" and head[8:12] == b"WEBP")
    )


def _check_body(kind: Kind, head: bytes) -> None:
    if kind == "video" and not looks_like_mp4(head):
        raise UnsafeDownloadError("下载内容不是 MP4（缺少 ftyp 文件头）")
    if kind == "image" and not looks_like_image(head):
        raise UnsafeDownloadError("下载内容不是图片（不是 PNG/JPEG/WebP/GIF）")


async def safe_download(
    url: str,
    output_path: str | os.PathLike[str],
    *,
    kind: Kind = "any",
    client: httpx.AsyncClient | None = None,
    auth_headers: Callable[[str], dict[str, str] | None] | None = None,
    allowed_hosts: Iterable[str] | None = None,
    allow_fake_ip_dns: bool | None = None,
    max_bytes: int | None = None,
    max_redirects: int = 5,
    timeout_sec: float = 300,
) -> int:
    """Download ``url`` to ``output_path`` under the rules in the module docstring.

    ``auth_headers(url)`` is asked on every hop and may return headers (for links on the
    provider's own API) or ``None`` (everything else). Returns the number of bytes written.
    """
    limit = int(max_bytes or DEFAULT_MAX_BYTES[kind])
    allowed = list(allowed_hosts) if allowed_hosts is not None else None
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_name(out.name + ".part")

    async def _run(http: httpx.AsyncClient) -> int:
        current = url
        for _ in range(max_redirects + 1):
            check_url(current, allowed_hosts=allowed, allow_fake_ip_dns=allow_fake_ip_dns)
            headers = auth_headers(current) if auth_headers else None
            async with http.stream("GET", current, headers=headers, follow_redirects=False) as resp:
                status = resp.status_code
                if status in REDIRECT_STATUSES:
                    location = resp.headers.get("location")
                    if not location:
                        raise UnsafeDownloadError(f"跳转缺少 location：{current[:80]}")
                    current = urljoin(current, location)
                    continue
                resp.raise_for_status()
                ctype = (resp.headers.get("content-type") or "").lower()
                if kind != "any" and ("text/html" in ctype or "json" in ctype):
                    raise UnsafeDownloadError(f"下载到的不是{'视频' if kind == 'video' else '图片'}（content-type={ctype}）")
                declared = int(resp.headers.get("content-length") or 0)
                if declared > limit:
                    raise UnsafeDownloadError(f"文件过大：{declared} 字节，上限 {limit}")
                total = 0
                head = b""
                with open(part, "wb") as f:
                    async for chunk in resp.aiter_bytes(_CHUNK):
                        total += len(chunk)
                        if total > limit:
                            raise UnsafeDownloadError(f"文件超过上限 {limit} 字节，已中止")
                        if len(head) < 16:
                            head += chunk[: 16 - len(head)]
                        f.write(chunk)
                _check_body(kind, head)
                os.replace(part, out)
                return total
        raise UnsafeDownloadError("跳转次数过多")

    try:
        if client is not None:
            return await _run(client)
        async with httpx.AsyncClient(timeout=timeout_sec, follow_redirects=False) as owned:
            return await _run(owned)
    finally:
        if part.exists():
            part.unlink()
