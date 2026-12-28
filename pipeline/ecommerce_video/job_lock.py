"""Serialize standalone writers before they read the manifest. The OS releases on exit."""
from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path


class JobBusy(RuntimeError):
    pass


@contextmanager
def writer_lock(folder: Path):
    # The manifest is replaced at each checkpoint. Lock a stable inode instead.
    # Never unlink a lock file while another process might still have it open.
    with (folder / ".writer.lock").open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise JobBusy(f"带货作业 {folder.name} 正在运行，请稍后用同一作业号续跑") from exc
        try:
            yield
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
