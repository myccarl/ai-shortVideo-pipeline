"""One HTML file a client can open to watch a finished product video and write what to change.

It carries the video itself and never goes online. It holds only what the client may see:
the film, the spoken lines and their times. No costs, models, scores or file paths.
"""
from __future__ import annotations

import base64
import hashlib
import html
import json
import re
from datetime import datetime
from pathlib import Path

from services.ecom import web_jobs
from services.ecom.web_jobs import EcomJobError

_PAGE = Path(__file__).with_name("review_file.html")
MAX_VIDEO_BYTES = 70 * 1024 * 1024  # base64 之后约 94 MB，再大手机浏览器容易打不开


def build(job_id: str) -> tuple[str, str]:
    """(file name, page). Uses the delivered version: with logo and price card, if any."""
    detail = web_jobs.get_job(job_id)
    if detail is None:
        raise EcomJobError("作业不存在")
    video = web_jobs.report_file(job_id, "video")
    if detail["status"] != "done" or video is None:
        raise EcomJobError("片子还没做好，做好后再导出审片文件")
    if video.stat().st_size > MAX_VIDEO_BYTES:
        raise EcomJobError("片子太大，做成审片文件后手机打不开，请直接发成片")
    report = web_jobs._read_json(web_jobs.job_dir(job_id) / "report.json")
    lines = {s.get("index"): str(s.get("narration") or "") for s in report.get("shots") or []}
    shots = [{"start": t["start"], "end": round(t["start"] + t["duration"], 3), "line": lines.get(t["shot"], "")}
             for t in report.get("timeline") or []]
    content = video.read_bytes()
    title = detail["title"] or "带货视频"
    version = datetime.fromtimestamp(video.stat().st_mtime).strftime("%m-%d %H:%M")
    data = {"id": hashlib.sha256(content).hexdigest()[:16], "title": title, "version": version, "shots": shots}
    cover = web_jobs.report_file(job_id, "cover")
    parts = {
        "__TITLE__": html.escape(title),
        "__VERSION__": version,
        "__POSTER__": f"data:image/jpeg;base64,{base64.b64encode(cover.read_bytes()).decode()}" if cover else "",
        "__DATA__": json.dumps(data, ensure_ascii=False).replace("<", "\\u003c"),
        "__VIDEO__": base64.b64encode(content).decode(),
    }
    # 一次替换完：标题里就算写了 __VIDEO__ 也不会被当成占位符
    page = re.sub("|".join(parts), lambda m: parts[m.group()], _PAGE.read_text(encoding="utf-8"))
    return f"{title[:40]} 审片.html", page
