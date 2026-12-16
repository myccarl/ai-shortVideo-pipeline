"""Let the hand-written fake HTTP clients in provider tests serve ``client.stream(...)``.

safe_download streams the body; the older fakes only implement ``get`` returning an
object with ``content`` / ``status_code`` / ``headers``. ``add_stream_support(FakeClient)``
adds a ``stream`` method that records the call through the fake's own ``get``.
"""
from __future__ import annotations


class _Streamed:
    def __init__(self, resp):
        self._resp = resp
        self.status_code = getattr(resp, "status_code", 200)
        raw = getattr(resp, "headers", None) or {}
        self.headers = {str(k).lower(): v for k, v in dict(raw).items()}

    def raise_for_status(self):
        return self._resp.raise_for_status()

    async def aiter_bytes(self, chunk_size: int = 65536):
        data = getattr(self._resp, "content", b"") or b""
        for i in range(0, len(data), chunk_size):
            yield data[i : i + chunk_size]


class _StreamContext:
    def __init__(self, awaitable):
        self._awaitable = awaitable

    async def __aenter__(self):
        return _Streamed(await self._awaitable)

    async def __aexit__(self, exc_type, exc, tb):
        return False


def _stream(self, method, url, **kwargs):
    assert method == "GET", method
    return _StreamContext(self.get(url, **kwargs))


def add_stream_support(cls):
    cls.stream = _stream
    return cls


# Bodies that pass safe_download's content checks, tagged so tests can compare them.
def mp4_bytes(tag: bytes = b"") -> bytes:
    return b"\x00\x00\x00\x18ftypmp42" + tag


def png_bytes(tag: bytes = b"") -> bytes:
    return b"\x89PNG\r\n\x1a\n" + tag
