"""Private immutable copies. Neither source paths nor user filenames are playback URLs."""
from __future__ import annotations

import hashlib
import mimetypes
import os
import shutil
import tempfile
from pathlib import Path

from fastapi import HTTPException

from config.settings import get_settings
from services.merchant import catalog, footage

MAX_UPLOAD = 256 * 1024**2
MAX_FILE = 2 * 1024**3
_CHUNK = 1024**2


def _folder(ws, oid, fingerprint, *, create=False):
    directory = Path(get_settings().data_dir)
    if create:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    for depth, name in enumerate(("merchant-canvas", catalog.digest([ws, oid]), catalog.digest(fingerprint))):
        directory = directory / name
        if directory.is_symlink():
            raise HTTPException(409, "私有成片目录已变化")
        if create and depth < 2:
            directory.mkdir(mode=0o700, exist_ok=True)
    return directory


def _filename(key, sha):
    return catalog.digest([key, sha])


def relative(ws, oid, fingerprint, key, sha):
    folder = _folder(ws, oid, fingerprint)
    return str((folder / _filename(key, sha)).relative_to(get_settings().data_dir))


def _sync_directory(folder):
    if os.name == "posix":
        descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def _copy_verified(original, target, sha):
    # Never share the mutable original inode.
    digest = hashlib.sha256()
    with footage._private_file(original, MAX_FILE) as src, target.open("xb") as out:
        while block := src.read(_CHUNK):
            digest.update(block)
            out.write(block)
        out.flush()
        os.fsync(out.fileno())
    if digest.hexdigest() != sha:
        raise HTTPException(409, "复制期间素材发生变化，请重新预检")


def prepare(ws, oid, plan):
    """Copy in private storage before taking any write lock. The caller owns the temporary directory."""
    staging = None
    try:
        folder = _folder(ws, oid, plan.snapshot["fingerprint"], create=True)
        if folder.exists():
            return None
        staging = tempfile.TemporaryDirectory(prefix=".stage-", dir=folder.parent)
        bundle = Path(staging.name) / "complete"
        bundle.mkdir(mode=0o700)
        for key, path in plan.files.items():
            sha = plan.hashes[key]
            _copy_verified(path, bundle / _filename(key, sha), sha)
        _sync_directory(bundle)
        return staging
    except BaseException as exc:
        if staging is not None:
            staging.cleanup()
        if isinstance(exc, ValueError):
            raise HTTPException(409, "来源文件已变化，请重新预检") from None
        if isinstance(exc, OSError):
            raise HTTPException(503, "无法持久化成片，请检查空间并沿用原请求号重试") from None
        raise


def publish(ws, oid, plan, staging):
    """Install a whole bundle under the workspace lock. Verify all bytes before DB commit.

    A crash between filesystem and DB commits leaves an unaddressable bundle.
    Replaying the same input verifies and adopts it; it never replaces a file.
    """
    try:
        folder = _folder(ws, oid, plan.snapshot["fingerprint"])
        if not folder.exists():
            if not staging:
                raise ValueError
            (Path(staging) / "complete").rename(folder)
        _sync_directory(folder)
        _sync_directory(folder.parent)
        assets = {}
        for key, path in plan.files.items():
            sha = plan.hashes[key]
            dest = folder / _filename(key, sha)
            size = dest.lstat().st_size
            mime = mimetypes.guess_type(path.name)[0]
            if not mime or not mime.startswith(("video/", "image/", "audio/")):
                mime = "application/octet-stream"
            assets[key] = {"sha256": sha, "size": size, "mime_type": "video/mp4" if key == "final" else mime}
        return assets
    except (ValueError, FileNotFoundError):
        raise HTTPException(409, "独立副本缺失，请核实原稿") from None
    except OSError:
        raise HTTPException(503, "无法持久化成片，请检查空间并沿用原请求号重试") from None


def verify_bundle(ws, oid, fp, assets):
    for key, item in assets.items():
        with read_asset(ws, oid, fp, key, item, 0, 0):
            pass


def read_asset(ws, oid, fp, key, item, start, end):
    """Only return the requested bytes, from exactly the stream that was verified."""
    path = _folder(ws, oid, fp) / _filename(key, item["sha256"])
    buf = tempfile.SpooledTemporaryFile(max_size=4 * _CHUNK)
    try:
        digest = hashlib.sha256()
        offset = 0
        with footage._private_file(path, MAX_FILE) as src:
            while block := src.read(_CHUNK):
                digest.update(block)
                if offset < end and offset + len(block) > start:
                    buf.write(block[max(0, start-offset):end-offset])
                offset += len(block)
        if offset != item["size"] or digest.hexdigest() != item["sha256"]:
            raise ValueError
        buf.seek(0)
        return buf
    except (OSError, ValueError):
        buf.close()
        raise HTTPException(409, "独立副本缺失或发生变化，已停止读取") from None


def copy_asset(view, key, dest):
    item = view["assets"][key]
    with read_asset(view["workspace_id"], view["order_id"], view["fingerprint"],
                    key, item, 0, item["size"]) as src, dest.open("xb") as out:
        shutil.copyfileobj(src, out)
