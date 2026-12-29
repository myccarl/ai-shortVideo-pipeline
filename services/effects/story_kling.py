"""One submission per unit. Polling and download can be repeated without a POST."""
import asyncio
import time

import httpx

from layers.L3_visual.providers import kling3
from layers.L3_visual.providers.safe_download import safe_download
from services.accounts.context import current
from services.generation.fakes import is_fake_pipeline_enabled

# Local review harness may explicitly enable this template for a signed-in workspace.
_local = None


def enable_local(workspace, key):
    global _local
    _local = (workspace, key.strip())


def account(image):
    if is_fake_pipeline_enabled():
        if not _local or current().is_system or current().workspace_id != _local[0] or not _local[1]:
            return None
        return "https://api-beijing.klingai.com", {"Authorization": "Bearer " + _local[1]}
    try:
        return kling3._base_url(), kling3._headers(image=image)
    except kling3.KlingApiKeyMissing:
        return None


class Rejected(Exception):
    """Provider explicitly rejected or terminated this task."""


async def submit(auth, path, payload):
    base, headers = auth
    async with httpx.AsyncClient(timeout=120, trust_env=False) as client:
        response = await client.post(base+path, headers=headers, json=payload)
        data = response.json()
        if data.get("code") not in (0, None):
            raise Rejected("可灵未接受该请求，请检查余额、素材和账户权限。")
        task_id = (data.get("data") or {}).get("id")
        if not task_id:
            raise RuntimeError("提交回执不完整")
        return str(task_id)


async def collect(auth, task_id, path, kind):
    base, headers = auth
    until = time.monotonic()+1200
    async with httpx.AsyncClient(timeout=45, trust_env=False) as client:
        while time.monotonic() < until:
            try:
                res = await client.get(base+kling3.TASKS_PATH, params={"task_ids": task_id}, headers=headers)
                res.raise_for_status()
                item = next((t for t in res.json().get("data") or []
                             if str(t.get("id") or t.get("task_id")) == task_id), {})
            except (httpx.HTTPError, ValueError):
                item = {}
            if item.get("status") in ("failed", "canceled", "cancelled"):
                raise Rejected("可灵本次任务失败或已取消，其他完成的素材已保留。")
            if item.get("status") == "succeeded":
                url = next(o["url"] for o in item["outputs"] if o.get("type") == kind and o.get("url"))
                await safe_download(url, path, kind=kind)
                return
            await asyncio.sleep(7)
    raise TimeoutError("待取回")
