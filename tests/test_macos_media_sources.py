"""Offline checks for the material shipped alongside the Apple silicon DMG."""
import io
import json
import shutil
import tarfile

import pytest

from scripts import macos_media_sources as media


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    dest = tmp_path / "media"
    dest.mkdir()
    for filename in ("ffmpeg", "ffprobe", "FFmpeg-build.txt", "FFmpeg-GPLv3.txt", "libabc.dylib"):
        (dest / filename).write_text(filename)
    cellar = tmp_path / "Cellar"
    keg = cellar / "abc" / "1.0"
    (keg / ".brew").mkdir(parents=True)
    archive = tmp_path / "abc.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        entry = tarfile.TarInfo("abc-1.0/docs/LICENSE.txt")
        entry.size = 3
        tar.addfile(entry, io.BytesIO(b"MIT"))
    rev = "b" * 40
    (keg / ".brew/abc.rb").write_text(
        'class Abc < Formula\n  url "https://example.org/abc.tar.gz"\n'
        f'  sha256 "{media.digest(archive)}"\n  license "MIT"\n'
        '  patch do\n    file "Patches/abc/fix.diff"\n  end\nend\n')
    (keg / "INSTALL_RECEIPT.json").write_text(json.dumps({"source": {"tap_git_head": rev}}))

    def fetch(urls, target, checksum):
        if target.suffix == ".diff":
            assert urls[0].endswith(f"/{rev}/Patches/abc/fix.diff")
            target.write_text("patch")
        else:
            assert media.digest(archive) == checksum
            shutil.copyfile(archive, target)

    monkeypatch.setattr(media, "download", fetch)
    ffmpeg = tmp_path / "ffmpeg.tar.xz"
    ffmpeg.write_bytes(b"ffmpeg source")
    media.collect(dest, cellar, {"libabc.dylib": keg / "lib/libabc.dylib"}, ffmpeg, "https://example.org")
    return dest


def test_sources_follow_installed_keg_and_include_recipe_and_patch(bundle):
    root = media.verify_sources(bundle)
    pkg = json.loads((root / "media.json").read_text())["abc"]
    assert pkg["files"] == ["libabc.dylib"] and pkg["version"] == "1.0"
    assert (root / "abc/abc.rb").is_file()
    assert (root / "abc/Patches/abc/fix.diff").read_text() == "patch"
    assert (bundle / "licenses/abc/docs-LICENSE.txt").read_text() == "MIT"


def test_distribution_rejects_untracked_library(bundle):
    (bundle / "extra.dylib").touch()
    with pytest.raises(RuntimeError, match="inventory"):
        media.verify_sources(bundle)


def test_distribution_rejects_missing_notice(bundle):
    (bundle / "licenses/abc/docs-LICENSE.txt").unlink()
    with pytest.raises(RuntimeError, match="license"):
        media.verify_sources(bundle)


def test_distribution_rejects_stale_source(bundle):
    (bundle.parent / "media-sources/abc/abc.tar.gz").write_bytes(b"wrong version")
    with pytest.raises(RuntimeError, match="checksum"):
        media.verify_sources(bundle)


def test_distribution_rejects_stale_build_patch(bundle):
    (bundle.parent / "media-sources/abc/Patches/abc/fix.diff").write_text("other")
    with pytest.raises(RuntimeError, match="Patch checksum"):
        media.verify_sources(bundle)


def test_glib_licenses_include_text_when_copying_is_a_symlink(tmp_path):
    archive = tmp_path / "glib.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        link = tarfile.TarInfo("glib/COPYING")
        link.type = tarfile.SYMTYPE
        link.linkname = "LICENSES/LGPL-2.1-or-later.txt"
        tar.addfile(link)
        entry = tarfile.TarInfo("glib/" + link.linkname)
        entry.size = 4
        tar.addfile(entry, io.BytesIO(b"LGPL"))
    dest = tmp_path / "notices"
    media.notices(archive, dest)
    assert (dest / "LICENSES-LGPL-2.1-or-later.txt").read_text() == "LGPL"
    assert not (dest / "COPYING").exists()


def test_unreviewed_x264_revision_cannot_reuse_old_archive():
    with pytest.raises(ValueError, match="x264 revision"):
        media.source_spec("x264", '  url "https://example.org/x264.git", revision: "new"')
