"""Offline scene fixtures. No real transport is accepted, even when API keys exist."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, get_args

import httpx

from layers.L3_visual.providers.base import ProviderPendingError
from layers.L3_visual.providers.kling_scene import build_scene_payload
from layers.L3_visual.providers.safe_download import safe_download
from layers.L3_visual.scene_contract import SceneInput

Scenario = Literal["single", "segments", "timeout", "failed", "duplicate", "invalid", "bad_media"]
# A literal public IP bypasses DNS in safe_download. MockTransport intercepts every request.
_HOST = "93.184.216.34"
_COLORS = ("0x194f89", "0x3f9eac", "0xe5c981", "0xba5544", "0x462954", "0x197742")


@dataclass(frozen=True)
class SceneResult:
    task_id: str
    files: tuple[Path, ...]
    planned_windows: tuple[tuple[str, int, int], ...]
    boundaries_verified: bool = False


def _atomic_json(path: Path, record: dict) -> None:
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as tmp:
        json.dump(record, tmp)
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, path)


def _video(scene: SceneInput, indices: list[int]) -> bytes:
    """A silent color per shot. Never manufacture a placeholder MP4 on encoder failure."""
    size = {"9:16": "720x1280", "16:9": "1280x720", "1:1": "720x720"}[scene.settings.aspect_ratio]
    cmd = ["ffmpeg", "-nostdin", "-v", "error"]
    for i in indices:
        source = f"color=c={_COLORS[i]}:s={size}:r=24:d={scene.shots[i].seconds}"
        cmd += ["-f", "lavfi", "-i", source]
    inputs = "".join(f"[{i}:v]" for i in range(len(indices)))
    cmd += ["-filter_complex", f"{inputs}concat=n={len(indices)}:v=1:a=0",
            "-an", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "sample.mp4"
        subprocess.run([*cmd, str(path)], check=True, timeout=60)
        return path.read_bytes()


class FakeSceneProvider:
    """Replay one offline job per render hash and sandbox. Use separate sandboxes for variants."""

    def __init__(self, root: Path, scenario: Scenario = "single"):
        if scenario not in get_args(Scenario):
            raise ValueError("未知模拟场景")
        self.root = root
        self.scenario = scenario
        self.submissions = 0
        self.polls = 0

    def submit(self, payload: dict, key: str) -> dict:
        self.submissions += 1
        return {"code": 0, "data": {"id": f"mock-{key}"}}

    async def poll(self, task_id: str, count: int) -> dict:
        await asyncio.sleep(0)
        self.polls += 1
        item = {"id": task_id, "status": "succeeded", "outputs": []}
        if self.scenario == "timeout":
            item["status"] = "processing"
        elif self.scenario == "failed":
            item["status"] = "failed"
        elif self.scenario != "invalid":
            n = count if self.scenario == "segments" else 1
            item["outputs"] = [{"type": "video", "url": f"https://{_HOST}/{task_id}/{i}.mp4"}
                               for i in range(n)]
            if self.scenario == "duplicate":
                item["outputs"] *= 2
        return {"code": 0, "data": [item]}

    async def _outputs(self, task_id: str, count: int, max_polls: int) -> list[str]:
        for _ in range(max_polls):
            response = await self.poll(task_id, count)
            if (not isinstance(response, dict) or response.get("code") != 0
                    or not isinstance(response.get("data"), list) or len(response["data"]) != 1):
                raise ValueError("场景任务回包无效")
            item = response["data"][0]
            if not isinstance(item, dict) or item.get("id") != task_id:
                raise ValueError("场景任务号不符")
            if item.get("status") in ("submitted", "processing"):
                continue
            if item.get("status") == "failed":
                raise RuntimeError("模拟整场生成失败")
            outputs = item.get("outputs")
            if item.get("status") != "succeeded" or not isinstance(outputs, list):
                raise ValueError("场景任务状态或输出无效")
            urls = []
            for output in outputs:
                if (not isinstance(output, dict) or output.get("type") != "video"
                        or not isinstance(output.get("url"), str) or not output["url"]):
                    raise ValueError("无效的视频回包")
                if output["url"] not in urls:
                    urls.append(output["url"])
            if len(urls) not in (1, count):
                raise ValueError("视频输出数量异常")
            return urls
        raise ProviderPendingError(f"等待超时，保留任务 {task_id}")

    async def render(self, scene: SceneInput, frame: bytes, *, max_polls: int = 3,
                     submitted_id: str | None = None) -> SceneResult:
        payload = build_scene_payload(scene, frame)
        key = scene.render_hash
        folder = self.root / key
        folder.mkdir(parents=True, exist_ok=True)
        checkpoint = folder / "task.json"
        if checkpoint.exists():
            record = json.loads(checkpoint.read_text())
        elif submitted_id:
            record = {"id": submitted_id}
        else:
            receipt = self.submit(payload, key)
            if (not isinstance(receipt, dict) or receipt.get("code") != 0
                    or not isinstance(receipt.get("data"), dict) or receipt["data"].get("id") != f"mock-{key}"):
                raise ValueError("场景提交回执无效")
            record = {"id": receipt["data"]["id"]}
            _atomic_json(checkpoint, record)
        task_id = record["id"]
        if task_id != f"mock-{key}":
            raise ValueError("任务与场景不符")

        windows = []
        offset = 0
        for shot in scene.shots:
            windows.append((shot.shot_id, offset, offset + shot.seconds))
            offset += shot.seconds

        def target(index: int) -> Path:
            return folder / f"video-{index}.mp4"

        def digest(path: Path) -> str:
            return hashlib.sha256(path.read_bytes()).hexdigest()

        hashes = record.get("hashes", [])
        if not isinstance(hashes, list) or len(hashes) not in (0, 1, len(scene.shots)):
            raise ValueError("已保存的视频清单无效")
        if hashes and all(target(i).is_file() and digest(target(i)) == h for i, h in enumerate(hashes)):
            return SceneResult(task_id, tuple(map(target, range(len(hashes)))), tuple(windows))

        count = len(scene.shots)
        urls = await self._outputs(task_id, count, max_polls)

        async def fixture(request: httpx.Request) -> httpx.Response:
            i = urls.index(str(request.url))
            if self.scenario == "bad_media":
                return httpx.Response(200, content=b"invalid")
            indices = list(range(count)) if len(urls) == 1 else [i]
            return httpx.Response(200, content=await asyncio.to_thread(_video, scene, indices))

        files = tuple(map(target, range(len(urls))))
        # Stage the complete set before making it available, even for segmented fixtures.
        with tempfile.TemporaryDirectory(dir=folder) as staging:
            async with httpx.AsyncClient(transport=httpx.MockTransport(fixture), trust_env=False) as client:
                for url, path in zip(urls, files):
                    await safe_download(url, Path(staging) / path.name, kind="video",
                                        allowed_hosts=[_HOST], client=client)
            for path in files:
                os.replace(Path(staging) / path.name, path)
        _atomic_json(checkpoint, {"id": task_id, "hashes": [digest(path) for path in files]})
        return SceneResult(task_id, files, tuple(windows))
