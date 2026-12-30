"""Job state files: written under the job's own lock, and despite brief readers."""
from __future__ import annotations

import os
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from core import files
from services.ecom import web_jobs


@pytest.fixture()
def job(tmp_path, monkeypatch):
    monkeypatch.setattr(web_jobs, "get_settings", lambda: SimpleNamespace(output_dir=str(tmp_path)))
    (tmp_path / "ecommerce" / "job1").mkdir(parents=True)
    return "job1"


def test_writer_can_save_state_and_still_excludes_everyone(job):
    with web_jobs.job_lock(job, write=True):
        web_jobs._update_state(job, status="running")
        web_jobs._update_state(job, status="done")    # replaces an existing file
        for write in (True, False):
            with pytest.raises(HTTPException) as busy, web_jobs.job_lock(job, write=write):
                pass
            assert busy.value.status_code == 409
    assert web_jobs._read_json(web_jobs.job_dir(job) / "web_job.json")["status"] == "done"


def test_readers_share_but_block_a_writer(job):
    with web_jobs.job_lock(job), web_jobs.job_lock(job):
        with pytest.raises(HTTPException), web_jobs.job_lock(job, write=True):
            pass
    with web_jobs.job_lock(job, write=True):          # released afterwards
        pass


def _blocked(monkeypatch, failures: int) -> list:
    calls, real = [], os.replace

    def replace(src, dst):
        calls.append(src)
        if len(calls) <= failures:
            raise PermissionError(13, "in use")
        real(src, dst)

    monkeypatch.setattr(files, "os", SimpleNamespace(name="nt", replace=replace))
    monkeypatch.setattr(files.time, "sleep", lambda _: None)
    return calls


def test_replace_waits_for_a_brief_reader(tmp_path, monkeypatch):
    (tmp_path / "a.tmp").write_text("new")
    (tmp_path / "a.json").write_text("old")
    calls = _blocked(monkeypatch, 3)
    files.replace_file(tmp_path / "a.tmp", tmp_path / "a.json")
    assert len(calls) == 4 and (tmp_path / "a.json").read_text() == "new"


def test_replace_gives_up_and_keeps_the_old_file(tmp_path, monkeypatch):
    (tmp_path / "a.tmp").write_text("new")
    (tmp_path / "a.json").write_text("old")
    calls = _blocked(monkeypatch, 99)
    with pytest.raises(PermissionError):
        files.replace_file(tmp_path / "a.tmp", tmp_path / "a.json")
    assert len(calls) == 8 and (tmp_path / "a.json").read_text() == "old"
