#!/usr/bin/env bash
# Run in a fresh Ubuntu 24.04 directory with the input archives under inputs/src.
set -euo pipefail
root="$PWD"
src="$root/inputs/src"
prefix="$root/prefix"
out="$root/winmedia"
kit="$root/sources"
mkdir -p "$prefix/include" "$prefix/lib" "$out/bin" "$kit/scripts" "$kit/inputs/src"
cp "$0" "$kit/scripts/windows_media.sh"
cp "$src/FFmpeg-GPLv3.txt" "$out/LICENSE"
cp "$src/FFmpeg-GPLv3.txt" "$kit/inputs/src/"
host=x86_64-w64-mingw32
export CC=$host-gcc-posix CXX=$host-g++-posix AR=$host-ar RANLIB=$host-ranlib
export CFLAGS="-O2 -I$prefix/include" CXXFLAGS="-O2 -I$prefix/include"
export LDFLAGS="-static -L$prefix/lib" PKG_CONFIG_LIBDIR="$prefix/lib/pkgconfig"
export PKG_CONFIG_PATH="$PKG_CONFIG_LIBDIR"
jobs=$(nproc)
if [[ ! -f $src/zlib.tar.gz ]]; then
    curl -fsSL --retry 3 --retry-all-errors https://zlib.net/zlib-1.4.tar.gz -o "$src/zlib.tar.gz"
fi
echo "02dd159783677a749c04adbdd02b55b8a2bcc7e054f51b76b549199a916ad584  $src/zlib.tar.gz" | sha256sum -c
cp "$src/zlib.tar.gz" "$kit/inputs/src/"
python3 - "$src" "$kit/inputs/src" <<'PY'
from pathlib import Path
import hashlib, json, shutil, sys
src, kit = map(Path, sys.argv[1:])
data = json.loads((src / "media.json").read_text())
packages = {}
for name in ("ffmpeg", "lame", "x264", "fribidi", "harfbuzz", "freetype", "libass"):
    p = data[name]
    archive = src / p["source"]
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == p["sha256"]
    target = kit / p["source"]
    target.parent.mkdir(exist_ok=True)
    shutil.copyfile(archive, target)
    if name != "ffmpeg":
        shutil.copytree(src / name / "notices", kit / name / "notices")
    packages[name] = {k: p[k] for k in ("source","url","sha256","license")}
(kit / "media.json").write_text(json.dumps(packages, indent=2))
PY
unpack() {
    cd "$root"
    echo "::group::Build $1"
    mkdir "$1"
    cd "$1"
    tar xf "$src/$2" --strip-components=1
}
install_lib() {
    make -s -j"$jobs"
    make -s install
    echo "::endgroup::"
}
common=(--host="$host" --prefix="$prefix" --disable-shared --enable-static)
unpack zlib zlib.tar.gz
make -s -j"$jobs" -f win32/Makefile.gcc PREFIX="$host-" CC="$CC" libz.a
cp libz.a "$prefix/lib/"
cp zlib.h zconf.h "$prefix/include/"
cp LICENSE "$kit/zlib-LICENSE"
echo "::endgroup::"
unpack x264 x264/x264.tar.gz
./configure --prefix="$prefix" --host="$host" --cross-prefix="$host-" --enable-static --disable-cli --disable-opencl
install_lib
unpack lame lame/lame-4.1.tar.gz
./configure "${common[@]}" --disable-decoder --disable-frontend
install_lib
unpack freetype freetype/freetype-2.15.0.tar.xz
./configure "${common[@]}" --without-zlib --without-png --without-bzip2 --without-brotli --without-harfbuzz
install_lib
unpack fribidi fribidi/fribidi-1.0.18.tar.xz
./configure "${common[@]}" --disable-docs
install_lib
unpack harfbuzz harfbuzz/harfbuzz-15.2.0.tar.xz
cmake -S . -B build -DCMAKE_SYSTEM_NAME=Windows -DCMAKE_INSTALL_PREFIX="$prefix" \
    -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF -DHB_HAVE_FREETYPE=ON \
    -DCMAKE_PREFIX_PATH="$prefix" -DCMAKE_CXX_FLAGS="-O2 -Wa,-mbig-obj" \
    -DHB_BUILD_GPU=OFF -DHB_BUILD_VECTOR=OFF -DHB_BUILD_RASTER=OFF -DHB_BUILD_SUBSET=OFF
cmake --build build --target install -j "$jobs"
echo "::endgroup::"
unpack libass libass/libass-0.17.5.tar.xz
LIBS="-lstdc++ -lwinpthread" ./configure "${common[@]}" --disable-fontconfig --enable-directwrite \
    --disable-libunibreak --disable-libiconv
install_lib
unpack ffmpeg ffmpeg.tar.xz
./configure --arch=x86_64 --target-os=mingw32 --enable-cross-compile --cross-prefix="$host-" \
    --cc="$CC" --cxx="$CXX" --pkg-config=pkg-config --pkg-config-flags=--static \
    --extra-cflags="-I$prefix/include" --extra-ldflags="-static -L$prefix/lib" \
    --extra-libs="-lfreetype -lstdc++ -lwinpthread -lgdi32" \
    --disable-autodetect --disable-shared --enable-static --disable-doc --disable-debug \
    --disable-ffplay --disable-network --enable-gpl --enable-version3 --enable-zlib \
    --enable-libx264 --enable-libmp3lame --enable-libfreetype --enable-libharfbuzz \
    --enable-libfribidi --enable-libass || { tail -100 ffbuild/config.log; exit 1; }
make -s -j"$jobs" ffmpeg.exe ffprobe.exe
cp ffmpeg.exe ffprobe.exe "$out/bin/"
"$host-objdump" -p "$out/bin/"*.exe | grep 'DLL Name:' | sort -u | tee "$kit/Windows-imports.txt"
if grep -Ei 'libgcc|libstdc|libwinpthread|libass|libx264|libfreetype|harfbuzz|fribidi|libmp3|zlib1' "$kit/Windows-imports.txt"; then exit 1; fi
echo "::endgroup::"
cp ffbuild/config.sh "$kit/ffmpeg-config.sh"
cd "$kit"
printf '%s\n' 'FFmpeg 8.1.4 and FFprobe, standalone Windows x64 GPLv3+ tools.' \
    'Unzip in an empty directory on Ubuntu 24.04, install build-essential cmake g++-mingw-w64-x86-64-posix nasm pkg-config curl python3 unzip zip, then run bash scripts/windows_media.sh.' \
    'Unmodified upstream sources, including zlib 1.4 (https://zlib.net/zlib-1.4.tar.gz), with versions, checksums and notices. Uses the FreeType Project (www.freetype.org).' > README.txt
zip -q -r -0 "$out/Windows-Media-Sources.zip" .
