import asyncio

import httpx
import pytest

from layers.L3_visual.providers.pixelrouter import _run


def test_pending_receipt_never_resubmits():
    calls = []

    def handler(req):
        calls.append(req.method)
        return httpx.Response(
            200,
            json={
                "status": "pending" if req.method == "POST" else "completed",
                "sandbox": False,
                "model": "test/art",
                "type": "image",
                "id": "live_" + "0" * 36,
                "output": "https://example.org/art.png",
                "cost_usd": 0.02,
                "retry_after_seconds": 1,
            },
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            job = await _run(
                client, "pr_live_fixture", {"type": "image", "model": "auto"}, 0.1
            )
            assert job["cost_usd"] == 0.02
            with pytest.raises(ValueError):
                await _run(client, "pr_live_fixture", {}, 0)

    asyncio.run(run())
    assert calls == ["POST", "GET"]


@pytest.mark.parametrize("failure", ["download", "submission", "poll"])
def test_retry_recovers_original_generation(tmp_path, monkeypatch, failure):
    import json
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from layers.L3_visual.providers import pixelrouter as provider

    dest = tmp_path / "shot.jpg"
    receipt = tmp_path / "shot.jpg.pixelrouter.json"
    job_id = "live_" + "a" * 36
    key = "pr_live_fixture"
    cfg = SimpleNamespace(
        pixelrouter_api_key=key,
        pixelrouter_max_usd=0.1,
        pixelrouter_image_model="auto",
        pixelrouter_upload_references=True,
    )
    monkeypatch.setattr(provider, "get_settings", lambda: cfg)
    calls = []
    posts = []
    ref = tmp_path / "ref.png"
    ref.write_bytes(b"test")
    client_type = httpx.AsyncClient

    def handler(request):
        if request.url.path.endswith("/uploads"):
            assert not calls
            return httpx.Response(200, json={"url": "https://example.org/reference"})
        calls.append(request.method)
        state = json.loads(receipt.read_text())
        if request.method == "POST":
            assert state["token"] == request.headers["Idempotency-Key"]
            posts.append((state["token"], request.content))
            if failure == "submission" and len(posts) == 1:
                raise httpx.ReadTimeout("outcome unknown")
        else:
            assert request.url.path.endswith("/" + job_id)
            assert state["id"] == job_id
            if failure == "poll" and len(calls) == 2:
                raise httpx.ReadTimeout("poll interrupted")
        return httpx.Response(
            200,
            json={
                "status": "pending"
                if failure == "poll" and len(calls) == 1
                else "completed",
                "id": job_id,
                "type": "image",
                "sandbox": False,
                "model": "demo",
                "cost_usd": 0.02,
                "output": "https://example.org/shot.jpg",
                "retry_after_seconds": 1,
            },
        )

    def make_client(**kwargs):
        return client_type(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", make_client)

    async def download(url, path, **kwargs):
        assert json.loads(receipt.read_text())["id"] == job_id
        if failure == "download" and len(calls) == 1:
            raise OSError("interrupted")
        path.write_bytes(b"ok")

    monkeypatch.setattr(provider, "safe_download", download)
    monkeypatch.setattr(provider.asyncio, "sleep", AsyncMock())

    def run(prompt):
        return asyncio.run(provider.text_to_image(prompt, dest, character_ref_path=ref))

    with pytest.raises(RuntimeError):
        run("blue mountain")
    assert key not in receipt.read_text() and "blue mountain" not in receipt.read_text()
    with pytest.raises(RuntimeError, match="differs"):
        run("different scene")
    assert run("blue mountain").local_path == dest
    assert dest.read_bytes() == b"ok"
    assert not receipt.exists()
    if failure == "submission":
        assert calls == ["POST", "POST"] and posts[0] == posts[1]
    else:
        assert calls == ["POST", "GET"] + (["GET"] if failure == "poll" else [])
