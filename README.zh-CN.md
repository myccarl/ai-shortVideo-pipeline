# myAiVideos

> 自动化短视频生产管线 —— 一条飞书指令，生成可发布的解说类成品视频。

[English](README.md) | **简体中文**

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

国内 AtomGit 托管：[ai-shortVideo-pipeline](https://atomgit.com/gcw_xb13HxDG/ai-shortVideo-pipeline)

GitHub 为主仓库，AtomGit 单向同步 GitHub 的更新，方便国内开发者访问。

## 简介

`myAiVideos` 是一套面向中文短视频内容生产的开源工程，覆盖**选题 → 创意 → 视觉 → 音频 → 后期 → 分发**全链路。以 FastAPI 为编排核心，Java 网关作中台治理层（鉴权 / 路由 / 熔断 / 计量 / 可观测），调度多种 AI 模型完成生成与质量门控。

适合的内容形态：

- 热搜解说 / 新闻快评
- 知识科普
- 情感故事
- 奇闻趣事
- 社会观察

## 核心特性

- **七层管线架构**：选题（L1）→ 创意（L2）→ 视觉（L3）→ 音频（L4）→ 后期（L5）→ 分发（L6）→ 优化（L7），层间解耦、可独立替换
- **多模型 failover + 熔断**：Java 网关聚合 DeepSeek / Qwen / GLM，Resilience4j 熔断保护，模型故障自动切换
- **AI 一致性治理**
  - Prompt 锚定：多段视频主体视觉一致性
  - CLIP 图文一致性门控：拦截跑题关键帧
  - 音画同步自动救援：4 档策略（音频变速 / 视频补齐 / 旁白重写）
- **全链路可观测**：trace_id 跨 Java/Python 双语言透传，Langfuse 调用树观测
- **计量与限流**：AOP 切面无侵入统计 token / 成本，按租户聚合
- **生产化能力**：SSE 实时进度、单段重生成、滚动日志归档

## 技术栈

| 层 | 组件 |
|---|---|
| 编排（Python） | FastAPI · asyncio · Pydantic · SQLAlchemy(asyncpg) · Alembic · ARQ |
| 网关（Java） | Spring Boot 3.5 · WebClient · Resilience4j · Caffeine · Prometheus |
| 前端 | Vue 3 · Vite · Vue Flow · Pinia · Tailwind |
| 数据 | PostgreSQL · Redis · MinIO |
| 可观测 | Langfuse · trace context propagation |
| AI 模型 | DeepSeek · Zhipu GLM-4V · Kling v2.5 · 火山引擎 / MiniMax TTS · faster-whisper |
| 容器 | Docker Compose |

## 架构总览

```
                +----------------+
                |   前端 / 飞书  |
                +--------+-------+
                         |
                +--------v-------+
                |  Java Gateway  |  JWT / TraceId / Router / Breaker / Meter
                +--------+-------+
                         |
                +--------v-------+
                |  FastAPI 编排  |  webhook · session · 任务编排
                +--+---------+---+
                   |         |
        +----------v---+   +-v-----------+
        |  ARQ Worker  |   | 7 层流水线  |
        +-----+--------+   +-+-----------+
              |              |
   +----------v--+    +------v-----------------+
   | Redis(队列) |    | DeepSeek / Kling / TTS |
   +-------------+    +------------------------+
```

更多细节见 [`architecture.md`](architecture.md)。

## 快速开始

### 环境要求

- Docker Desktop ≥ 24
- Node.js ≥ 20（仅前端开发用）
- Python ≥ 3.11（仅本地直跑 / 跑测试用）

### 一键启动

```bash
# 1. 克隆并准备环境变量
git clone <your-fork>.git
cd myAiVideos
cp .env.example .env
# 编辑 .env，至少填入 AI 模型 API key

# 2. 启动后端（postgres + redis + orchestrator + worker）
docker compose up -d postgres redis orchestrator worker

# 3. 跑数据库迁移
docker compose exec -T orchestrator alembic upgrade head

# 4.（可选）启动 Java 网关
docker compose up -d gateway

# 5. 启动前端
cd sl-vue && npm install && npm run dev
```

健康检查：

- Python API：<http://localhost:8000/health>
- Java Gateway：<http://localhost:8080/actuator/health>
- 前端：<http://localhost:5173>

### 本机启动 Web 工作台（无需飞书 / 支持本地零成本假管线）

不接飞书即可在电脑浏览器完成**新建选题 → 写稿选方案 → 编辑分镜 → 逐段生成与审核 → 成片播放下载与 1–10 打分**全流程：

```bash
# 1. 启动 PostgreSQL（或使用已有实例）并执行数据库迁移
docker compose up -d postgres
alembic upgrade head

# 2. 启动后端 FastAPI（本地联调可加 WEB_FAKE_PIPELINE=1 开启假管线模式，无需外部 API Key）
WEB_FAKE_PIPELINE=1 uvicorn main_v2:app --host 0.0.0.0 --port 8000 --reload
# 安全说明：未设置 WEB_ACCESS_TOKEN 时仅放行本机回环地址（127.0.0.1 / ::1），非本机访问一律返回 401。
# 局域网/生产环境部署时请在服务端设置 WEB_ACCESS_TOKEN，并在页面右上角「访问令牌」按钮中输入（仅存于浏览器 localStorage）。
# 切勿在生产构建中配置 VITE_WEB_ACCESS_TOKEN（Vite 会将 VITE_* 变量打入前端 JS 产物，该变量仅供本机开发使用）。

# 3. 新开终端启动前端 Vue 3 工作台
cd sl-vue
cp .env.example .env   # 默认 VITE_USE_MOCK=false，Vite 自动将 /api 代理到 http://localhost:8000
npm install
npm run dev
```

打开浏览器访问 <http://localhost:5173> 即可使用工作台。
> **提示**：`WEB_FAKE_PIPELINE=1` 会将 LLM / 可灵 / TTS / BGM 替换为本地确定性模拟，并用 `ffmpeg` 现场合成可播放的 9:16 MP4 与封面图，仅用于本机演示与自动化测试，**严禁在生产环境开启**。

详细步骤、不同场景启动方式、故障排查见 [`docs/启动-停止脚本.md`](docs/启动-停止脚本.md)。

### 配置说明

核心环境变量（完整列表见 `.env.example`）：

| 变量 | 用途 |
|---|---|
| `DEEPSEEK_API_KEY` | 文本 LLM |
| `GLM_API_KEY` | 多模态审核 |
| `KLING_ACCESS_KEY` / `KLING_SECRET_KEY` | 文生图 / 图生视频 |
| `ATLASCLOUD_API_KEY` | 可选 Atlas Cloud Media API 后端；当 `VISUAL_IMAGE_PROVIDER` 或 `VISUAL_VIDEO_PROVIDER` 设为 `atlascloud` 时使用 |
| `UBERLLM_API_KEY` | 可选 [MartLLM](https://martllm.com/docs/media) 后端（一个 key 同时调用图片和视频模型）；当 `VISUAL_IMAGE_PROVIDER` 或 `VISUAL_VIDEO_PROVIDER` 设为 `uberllm` 时使用 |
| `OPENROUTER_API_KEY` | 可选 [OpenRouter](https://openrouter.ai) 后端（图片 `/api/v1/images` 与视频 `/api/v1/videos`）；当 `VISUAL_IMAGE_PROVIDER` 或 `VISUAL_VIDEO_PROVIDER` 设为 `openrouter` 时使用 |
| `WANYOU_API_KEY` | 可选 [万有引力 API（`lxmone.xyz`）](https://lxmone.xyz) 后端（图片 `/v1/images/*` 及 Seedance 2.5 / 2.0、Wan 3.0、MiniMax H3 视频 `/v1/videos`）；当 `VISUAL_IMAGE_PROVIDER` 或 `VISUAL_VIDEO_PROVIDER` 设为 `wanyou` 时使用 |
| `ATLARA_API_KEY` | 可选 [Atlara](https://atlara.ai) 文生图后端（兼容 OpenAI 的图片接口，FLUX.2 模型）；当 `VISUAL_IMAGE_PROVIDER` 设为 `atlara` 时使用 |
| `VOLCENGINE_TTS_*` 或 `MINIMAX_TTS_*` | 语音合成 |
| `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` | 链路观测（可选）|
| `GATEWAY_AUTH_JWT_SECRET` | Java 网关 JWT 签名（≥ 32 字节）|

## 项目结构

```
myAiVideos/
├── api/                  FastAPI 路由（webhook、storyboard、clip）
├── config/               配置、Skill 模板、角色、风格
├── core/                 trace context、langfuse 客户端、日志、调度
├── db/                   SQLAlchemy 模型、Alembic 迁移
├── integrations/         外部模型客户端封装
├── layers/               七层管线主体
│   ├── L1_trending/      选题：热搜抓取与排序
│   ├── L2_creative/      创意：脚本生成、Prompt 编排、锚定
│   ├── L3_visual/        视觉：文生图、图生视频、CLIP 一致性
│   ├── L4_audio/         音频：TTS、混音、时长规划
│   ├── L5_postprod/      后期：音画同步、救援、字幕、封面
│   ├── L6_distribution/  分发：成片回传
│   └── L7_optimization/  优化：质量评分、数据回流
├── scripts/              运维脚本、回填脚本
├── sl-vue/               Vue 3 前端
├── gateway/              Java Spring Boot 网关（见 gateway/README.md）
├── tests/                pytest 测试
├── docs/                 模块文档
├── docker-compose.yaml   多容器编排
├── Dockerfile            Python 镜像
└── main_v2.py            FastAPI 入口
```

## 文档目录

- [`architecture.md`](architecture.md) —— 总体架构与数据流
- [`docs/操作使用手册.md`](docs/操作使用手册.md) —— 操作使用手册：飞书接入 / 测试 / 日常维护（English: [`docs/operations-manual.md`](docs/operations-manual.md)）
- [`docs/启动-停止脚本.md`](docs/启动-停止脚本.md) —— 跨平台启停 / 日志 / 排障指南
- [`gateway/README.md`](gateway/README.md) —— Java 网关（鉴权 / 路由 / failover / 熔断 / 计量）

## 开发

### 跑测试

```bash
docker compose exec -T orchestrator pytest tests/ -q
```

### 真实端到端冒烟脚本（`scripts/smoke_real_e2e.py`）

> ⚠️ **费用提示：会产生真实 API 费用！** 不带 `--fake` 运行该脚本会直接调用真实的 LLM、可灵视频生成与语音合成 API 并产生费用。务必设置 `--max-cost`（人民币上限），预估成本超过上限时脚本会直接拒绝运行。

```bash
# 真实 API 端到端冒烟（不经过飞书和 Web，直接调用 orchestrator；限制 2 段、预算上限 ¥5）
python scripts/smoke_real_e2e.py \
  --theme "为什么很多人越自律越焦虑" \
  --style hot_news_commentary \
  --clips 2 \
  --max-cost 5

# 零成本本地假管线演练（不调付费 API，但仍真实走完转场、混音、响度与字幕流程）
python scripts/smoke_real_e2e.py \
  --theme "为什么很多人越自律越焦虑" \
  --clips 3 \
  --choice 2 \
  --max-cost 5 \
  --fake
```

运行完成后，会在成片同目录输出最终 MP4 以及 `quality_report.json`、`quality_report.md`（包含响度、字幕、转场等指标与所有降级告警）。

### 视频模型 A/B 对比（`scripts/ab_providers.py`）

> ⚠️ **费用提示：不带 `--fake` 会调用多家付费视频模型。** `--max-cost` 必填，预估超出直接拒绝运行；单价未核实的模型会单独提示。

同一份分镜、同一组首帧和角色参考图、同一条配音和后期，只换视频模型；输出各家成片、`ab_report.md` 和可盲评的 `ab_compare.html`（并排同步播放，先打分再揭晓模型名）。

```bash
# 零成本演练
python scripts/ab_providers.py --fake --storyboard scripts/ab_storyboards/sample_3clips.json \
  --providers kling,kling3,kling4_flash,atlascloud --max-cost 50
# 真实对比（需在 .env 配好对应密钥，可灵新版接口要 KLING_API_KEY）
python scripts/ab_providers.py --storyboard scripts/ab_storyboards/sample_3clips.json \
  --providers kling,kling4_flash --max-cost 30
```

可选模型与能力见 Web「新建项目」页的「视频模型」下拉，或 `docs/round2_report.md` 的能力表。

### 修改 Python 代码后

```bash
docker compose build orchestrator
docker compose up -d --force-recreate --no-build orchestrator worker
```

> 注意：`docker compose restart` **不会**重新构建镜像，源代码改动需走上面两步。

### 数据库迁移

```bash
docker compose exec -T orchestrator alembic upgrade head
# 创建新迁移
docker compose exec -T orchestrator alembic revision -m "your message"
```

## 贡献

欢迎提交 Issue 与 Pull Request。建议先通过 Issue 讨论较大改动的设计方向。

## License

MIT —— 详见 [`LICENSE`](LICENSE)。

## 致谢

本项目集成了多个优秀开源模型与商业 AI 服务，包括但不限于：DeepSeek、智谱 GLM、可灵 AI、火山引擎 TTS、faster-whisper、Langfuse、Resilience4j。
