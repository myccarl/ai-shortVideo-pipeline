# 价格卡的渲染组件（HyperFrames）：在 Node 镜像里按锁定版本装好，成品镜像只拷结果
FROM docker.m.daocloud.io/library/node:24-trixie-slim AS motion
WORKDIR /motion
COPY motion/package.json motion/package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund

# 系统层：ffmpeg、字体，以及价格卡要用的 Chrome（无界面版）和 Node
# 单独一个阶段，改了这里可以用 --target system 先验证，不用等下面的 torch
FROM docker.m.daocloud.io/library/python:3.11-slim-trixie AS system

# 换国内镜像源；这个源慢时可以换：docker compose build --build-arg DEBIAN_MIRROR=mirrors.cloud.tencent.com
ARG DEBIAN_MIRROR=mirrors.aliyun.com
RUN sed -i "s|deb.debian.org|${DEBIAN_MIRROR}|g" /etc/apt/sources.list.d/debian.sources

# 网络差时逐个下载并重试，不然断一次整个构建就失败
RUN printf 'Acquire::Retries "8";\nAcquire::http::Pipeline-Depth "0";\n' > /etc/apt/apt.conf.d/80-retries

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg fonts-wqy-zenhei fonts-wqy-microhei curl \
    libsndfile1 chromium-headless-shell \
    && rm -rf /var/lib/apt/lists/* \
    && fc-cache -fv

COPY --from=motion /usr/local/bin/node /usr/local/bin/node
# 渲染器用哪个 Chrome；容器内存和 CPU 有限（见 docker-compose.yaml），只开一个渲染进程
ENV HYPERFRAMES_BROWSER_PATH=/usr/bin/chromium-headless-shell \
    MOTION_WORKERS=1

WORKDIR /app
COPY --from=motion /motion/node_modules ./motion/node_modules

FROM system

COPY requirements.txt .

# D41-B: torch — 走清华 PyPI（pytorch.org CDN 国内严重不稳，networkx 等小包 4KB/s 卡死）
# 代价：清华 PyPI 上的 torch 是 CUDA bundled 版本，镜像会 +1-2GB
# 收益：build 稳定可重复，CDN 不抽风。如果磁盘紧张需切回 CPU 版，恢复 --index-url https://download.pytorch.org/whl/cpu
RUN pip install --no-cache-dir --timeout 300 --retries 10 \
    -i https://pypi.tuna.tsinghua.edu.cn/simple/ \
    --trusted-host pypi.tuna.tsinghua.edu.cn \
    'torch>=2.0,<3'

# 清华 PyPI 镜像 + timeout/retries（生产实战：腾讯云镜像偶发慢/超时导致 build 中断）
RUN pip install --no-cache-dir --timeout 120 --retries 5 \
    -i https://pypi.tuna.tsinghua.edu.cn/simple/ \
    --trusted-host pypi.tuna.tsinghua.edu.cn \
    -r requirements.txt

COPY . .

CMD ["uvicorn", "main_v2:app", "--host", "0.0.0.0", "--port", "8000"]
