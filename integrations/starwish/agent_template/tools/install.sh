#!/bin/sh
# 在 harness VM 的构建阶段运行（Debian，root）。只装电商视频管线需要的轻量依赖：没有 torch / 数据库。
set -e
apt-get install -y --no-install-recommends ffmpeg fonts-noto-cjk
pip install --no-cache-dir --target .pydeps -r tools/requirements.txt
chmod 755 tools/ecom-video
