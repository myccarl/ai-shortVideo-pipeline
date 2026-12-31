"""The review file a client opens: self-contained, and nothing in it they should not see."""
import base64
import json
import re

import pytest

from services.ecom import review_file, web_jobs
from tests.test_ecom_web import client, env, quota_db  # noqa: F401

JOB = "web-20260101-000000-abcdef"


@pytest.fixture
def film(tmp_path, monkeypatch):
    detail = {"title": "茶</title><script>alert(1)</script>__VIDEO__", "status": "done"}
    (tmp_path / "final.mp4").write_bytes(b"film bytes")
    (tmp_path / "cover.jpg").write_bytes(b"cover bytes")
    (tmp_path / "report.json").write_text(json.dumps({
        "cost": {"total": 1.99}, "video": "D:/secret/final.mp4",
        "timeline": [{"shot": 0, "start": 0.0, "duration": 2.3}, {"shot": 1, "start": 2.3, "duration": 4.0}],
        "shots": [{"index": 0, "narration": "第一句</script>", "consistency": 9.5, "fallback": "budget_hero"},
                  {"index": 1, "narration": "第二句"}]}), encoding="utf-8")
    monkeypatch.setattr(web_jobs, "get_job", lambda job_id: detail)
    monkeypatch.setattr(web_jobs, "job_dir", lambda job_id: tmp_path)
    monkeypatch.setattr(web_jobs, "report_file", lambda job_id, kind, **kw: tmp_path / {"video": "final.mp4", "cover": "cover.jpg"}[kind])
    return detail


def _part(page, name):
    return re.search(rf'<script type="[^"]+" id="{name}">(.*?)</script>', page, re.S).group(1)


def test_the_page_carries_the_film_and_only_what_the_client_may_see(film):
    name, page = review_file.build(JOB)
    assert name.endswith("审片.html")
    assert base64.b64decode(_part(page, "video")) == b"film bytes"
    data = json.loads(_part(page, "data"))
    assert set(data) == {"id", "title", "version", "shots"} and data["title"] == film["title"]
    assert data["shots"] == [{"start": 0.0, "end": 2.3, "line": "第一句</script>"}, {"start": 2.3, "end": 6.3, "line": "第二句"}]
    for hidden in ("1.99", "secret", "9.5", "budget_hero", "/api/", JOB, "http://", "https://"):
        assert hidden not in page
    assert "<script>alert" not in page and "default-src 'none'" in page


def test_an_unfinished_or_huge_film_is_refused(film, monkeypatch):
    monkeypatch.setattr(review_file, "MAX_VIDEO_BYTES", 3)
    with pytest.raises(web_jobs.EcomJobError, match="太大"):
        review_file.build(JOB)
    film["status"] = "running"
    with pytest.raises(web_jobs.EcomJobError, match="还没做好"):
        review_file.build(JOB)


@pytest.mark.asyncio
async def test_download(client, film):  # noqa: F811
    url = f"/api/v1/web/ecom/jobs/{JOB}/review-file"
    resp = await client.get(url)
    assert resp.status_code == 200 and resp.headers["content-disposition"].startswith("attachment;")
    film["status"] = "waiting"
    assert (await client.get(url)).status_code == 409
