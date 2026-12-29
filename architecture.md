# Architecture

> 本文档描述 `myAiVideos` 的整体架构、运行时拓扑、数据流和核心治理机制。上手与配置见 [README](README.zh-CN.md)，部署运维见 [`docs/operations-manual.md`](docs/operations-manual.md)。

## 1. 概述

`myAiVideos` 是一个自动化短视频生产管线，包含两条生产线：

- **七层主管线**：选题 → 写稿 → 分镜 → 逐段生成与审核 → 后期 → 交付 → 数据回流，产出知识科普、热搜解说等短视频。
- **电商带货管线**（`pipeline/ecommerce_video`）：商品图 + 卖点 → 9:16 带货成片。独立于七层管线，但复用其视频后端和配音能力。

七层主管线：

| 层 | 职责 | 主要技术 |
|---|---|---|
| L1 选题 | 抓取与排序热搜话题，参考历史爆款 | HTTP 抓取、可做性评估 |
| L2 创意 | 脚本、分镜、Prompt 编排、一致性锚定、爆款结构库 | DeepSeek LLM、Skill 模板 |
| L3 视觉 | 文生图、图生视频、CLIP 一致性门控、文字伪影检测 | 可插拔后端（可灵 / Atlas Cloud / OpenRouter 等）、Chinese-CLIP、GLM-4V |
| L4 音频 | TTS、时长规划、BGM / 音效、混音 | 火山 / MiniMax TTS、FFmpeg |
| L5 后期 | 音画同步检测与救援、字幕、封面、多比例输出 | FFmpeg |
| L6 分发 | 成片回传 | 飞书 / 网页工作台 |
| L7 优化 | 质量评分、批评引擎 | LLM 评估 |

每层是 `layers/` 下独立的 Python 包，可单独替换；层间通过 Pydantic schema 约定输入输出。各层运行在同一个编排进程里，由 `services/generation` 串起来。

## 2. 运行时拓扑

```
 飞书机器人          网页工作台 (sl-vue)       分镜画布 (sl-vue)      命令行 scripts/ · Starwish
     │                     │                        │                         │
POST /webhook/feishu   /api/v1/web/*                │                         │
     │              (Vite 代理直连 8000)     +-------v--------+                 │
     │                     │                |  Java Gateway  |                 │
     │                     │                | JWT·限流·熔断   |                 │
     │                     │                +-------+--------+                 │
     │                     │     /api/v1/storyboards · clips · frames · jobs    │
     v                     v                        v                         v
  +-------------------------------------------------------+        直接调用管线模块
  |        FastAPI orchestrator  (main_v2:app, 8000)       |
  |  进程内后台任务 —— 生成排队：全站限并发、每个客户限份额    |
  +------+------------------+-----------------------+-----+
         | enqueue          |                       |
         v                  v                       v
  +-------------+    +-------------+     +---------------------------+
  | ARQ Worker  |    | PostgreSQL  |     | 外部 AI 接口                |
  +------+------+    |  (asyncpg)  |     | LLM / 视频 / 图片 / TTS      |
         |           +-------------+     | 结果下载统一走 safe_download  |
  +------v------+                        +---------------------------+
  |    Redis    |    本地产物目录 output/（成片、片段、封面、带货任务）
  +-------------+
```

### 入口

| 入口 | 路径 | 说明 |
|---|---|---|
| 飞书机器人 | `POST /webhook/feishu` → `api/webhooks.py`、`api/feishu_ops.py` | 文本指令、角色切换、数据录入；直接发 `.xlsx` / `.csv` 导入发布数据 |
| 网页工作台 | `/api/v1/web/*` → `api/web_api.py` | 项目、分镜编辑、逐段生成与审核、SSE 进度、角色资产、发布数据导入 |
| 网页带货视频 | `/api/v1/web/ecom/*` → `api/ecom_api.py` | 上传商品图建任务、进度、播放下载、续跑；商品库、品牌包 |
| 分镜画布 | Java 网关 → `api/storyboard_api.py`、`api/clip_api.py` | 画布编辑、单段重生成（入 ARQ 队列） |
| 命令行 | `scripts/` | 冒烟跑、后端 A/B、带货视频、发布数据导入 |
| Starwish 上架 | `integrations/starwish/ecom_job.py` | 按 Starwish 任务约定调用带货管线 |

### 容器组成（`docker-compose.yaml`）

| 容器 | 用途 |
|---|---|
| `postgres` | 业务主库 |
| `redis` | ARQ 任务队列 + 缓存 |
| `orchestrator` | FastAPI 主服务（`main_v2:app`），监听 8000 |
| `worker` | ARQ worker（`core.scheduler.WorkerSettings`），处理排队任务 |
| `gateway` | Java 网关，监听 8080 |
| `minio` / `minio-init` | 对象存储，compose 中预留；当前 Python 代码未直接使用，产物落在本地 `output/` |

## 3. 主流程数据流

### 3.1 七层主管线（飞书 / 网页工作台）

```
1.  触发：飞书指令，或网页「新建项目」
        │
2.  L1_trending：选题，或直接用用户给的话题
        │
3.  L2_creative：生成多套脚本方案 → 用户选方案
        │
4.  L2_creative.storyboard_engine / prompt_director：分镜 + 主体视觉锚点（网页可逐镜编辑）
        │
5.  L3_visual.text_to_image：首帧 + CLIP 一致性评分 + GLM-4V 文字伪影检测
        │
6.  L3_visual.providers.registry：按配置选视频后端生成片段，失败按 VIDEO_PROVIDER_FALLBACK 换后端
        │
7.  逐段审核：通过 / 重生成（飞书指令或网页按钮）
        │
8.  L4_audio：TTS 配音、时长规划、BGM / 音效、混音
        │
9.  L5_postprod.av_sync：音画漂移检测 → av_sync_rescue 自动救援（变速 / pad / 旁白重写）
        │
10. L5_postprod：字幕、封面、拼接压缩
        │
11. L7_optimization.quality_gate：质量评分
        │
12. L6 交付：飞书回传 / 网页播放下载与 1–10 打分
        │
13. 数据回流：发布后导入平台数据 → video_metrics（见 3.3）
```

编排代码在 `services/generation/`：`orchestrator.py`（主流程）、`gate.py`（生成排队）、`notifier.py` / `web_notifier.py`（飞书与网页两种进度推送）、`persistence.py`、`cost.py`。

### 3.2 电商带货管线

```
商品图 + 标题 / 卖点 / 价格
   │
understand  商品理解：GLM-4V 看图 + DeepSeek 归纳，判定品类玩法（服装 / 硬货）
   │
assets      素材体检与清理：抹掉角标、贴纸、水印
   │
script      带货脚本 + 分镜（按品类 playbook）
   │
claims      卖点校验：删掉商品信息里没有依据的说法，给出合规提示
   │
voiceover   逐镜配音
   │
frames      逐镜首帧（服装可生成上身场景）
   │
clips       逐镜视频：共用 L3 视频后端注册表，商品一致性校验不达标则重试，超预算改本地运镜
   │
assemble    字幕、价格牌、BGM、封面 → final.mp4 + report.json
```

- 每一步写入 `output/ecommerce/<job_id>/manifest.json`，同一任务再跑会从断点续，已生成的付费镜头不重复扣费。
- 网页入口由 `services/ecom/web_jobs.py` 管理：校验、后台运行（与七层管线共用生成队列）、按 manifest 推算进度、服务重启后标记「已中断」可续跑。
- 商家素材（`services/ecom/library.py`）：商品库存在 `output/products/<id>/`，品牌包存在 `output/brand_kits/<id>/`，都是文件、软删除。任务可以直接引用商品库的图。
- 品牌包套用（`services/ecom/branding.py`）：成片完成后在本机用 ffmpeg 叠 logo、接片尾，写到 `final_branded.mp4` / `cover_branded.jpg`，管线产出的 `final.mp4` 不动；换品牌包或去掉品牌都不重新生成、不花钱。
- 原 `pipeline/product_video` 保留不动。

### 3.3 发布数据回流

```
创作者后台导出的作品数据（抖音 / 视频号，.xlsx / .csv）
   │  飞书发文件 / POST /api/v1/web/metrics/import / scripts/import_metrics.py
   v
services/feedback/export_parser   识别表头，解析「1.2万」「35%」等格式
   │
services/feedback/matcher         按视频 ID → 已知链接 → 标题模糊匹配到我们生成的视频
   │
services/feedback/metrics_import  写入 video_metrics 快照，rules.is_viral 自动标爆款
   │
读取方统一用 queries.latest_metric_ids()（每个视频每个平台只取最新快照）：
   L1 recommender（选题排序）· L2 structure_library（爆款结构库）· core/dreaming_scheduler（记忆提炼）
```

详见 [`docs/metrics-import.md`](docs/metrics-import.md)。

## 4. 核心治理机制

### 4.1 中台（Java Gateway）

- **JWT 鉴权**：画布类请求经网关 `JwtAuthFilter` / `JwtService` 验证
- **LLM Router**：DeepSeek → Qwen → GLM 三模型 failover，区分业务错误（4xx）和上游故障（5xx / timeout）
- **熔断**：Resilience4j 三态（CLOSED / OPEN / HALF_OPEN）保护下游
- **限流**：网关层抵御突发流量
- **计量**：AOP 切面统计 token / 成本，按租户聚合到 `billing_daily`
- **TraceId 注入**：MDC 注入并透传至下游 Python 服务

网页工作台不经网关，由 FastAPI 自己鉴权（`api/web_api.py` 的 `require_web_auth`）：

- **工作区与账号**（`services/accounts/`）：每个客户一个工作区；管理员开通账号，成员用账号密码登录（scrypt 加盐哈希，会话令牌只存 SHA-256，30 天有效；同一账号 15 分钟内输错 5 次暂停登录）。
- **数据隔离**：每个请求解析出当前账号及其工作区（`services/accounts/context.py`，contextvar，后台任务继承），项目、自建角色、带货视频、商品库、品牌包都只在本工作区可见；示例角色所有工作区共享。
- **兼容**：`WEB_ACCESS_TOKEN`（未设置时为本机回环访问）视为管理员、落在默认工作区；飞书、命令行、ARQ worker 等非网页入口也落在默认工作区。迁移 018 之前的数据都在默认工作区。
- **旧接口**：`/api/v1/storyboards/*`、`/api/v1/clips/*/regenerate`、`/api/v1/jobs/*` 同样要登录，并按工作区隔离（分镜归属它的网页项目所在工作区，没有网页项目的归默认工作区）。Java 网关调用 Python 时带 `WEB_ACCESS_TOKEN`。
- **飞书回调**：设置 `FEISHU_VERIFICATION_TOKEN` 后，`/webhook/feishu` 校验事件里的 Verification Token，不对就 401。
- **每月额度**（`services/accounts/usage.py`，表 `usage_charges`）：付费生成开始前按预估占用额度（视频项目、重生成镜头、角色多视角、带货视频），超过工作区每月上限就返回 402；带货视频跑完后按实际花费结算。月份按北京时间。重拍时供应商接了任务、扣没扣费还不清楚的，按估价保留为「待核实」；管理员对过供应商账单后，在「客户管理」的费用明细里确认已扣费或已退款，退款会退回额度和项目预算，任务号、原金额和确认人一并保留。

### 4.2 AI 质量门控

| 阶段 | 机制 | 文件 |
|---|---|---|
| 脚本生成 | LLM 输出 JSON schema 校验、失败自动重稿 | `layers/L2_creative/chains.py` |
| 多段一致性 | Prompt 锚定：抽取首段视觉锚点强制注入后续段 | `layers/L2_creative/prompt_director/anchors.py` |
| 关键帧一致性 | Chinese-CLIP 评分 + 阈值告警 | `layers/L3_visual/clip_consistency.py` |
| 画面文字伪影 | GLM-4V 检查首帧里的乱码字母，送视频前拦截 | `layers/L3_visual/text_artifact_guard.py` |
| 视频后端参数 | 后端不支持的参数直接报错，不悄悄改写 | `layers/L3_visual/providers/` |
| 音画同步 | 漂移三档分类（pass / soft_fix / hard_fail） | `layers/L5_postprod/av_sync.py` |
| 音画自动救援 | 4 档策略链（atempo / pad / 旁白重写 / hard_fail） | `layers/L5_postprod/av_sync_rescue.py` |
| 带货卖点 | 删除无依据卖点、合规提示 | `pipeline/ecommerce_video/claims.py`、`compliance.py` |
| 带货成片 | 检查视频轨、音频轨和时长 | `integrations/starwish/ecom_job.py` |

### 4.3 可插拔视觉后端

- **视频**：`layers/L3_visual/providers/registry.py` 维护后端注册表（能力、时长范围、单价、是否已配置密钥）。`VISUAL_VIDEO_PROVIDER` 选默认后端，`VIDEO_PROVIDER_FALLBACK` 定义失败后的替补顺序；每段按后端单价记成本。
- **图片**：`layers/L3_visual/providers/image_backends.py` 自动发现各后端模块，`VISUAL_IMAGE_PROVIDER` 选择。
- 当前接入：可灵 2.5 / 3.0 / 4.0 Flash、Atlas Cloud、MuAPI、MartLLM、Fliq、OpenRouter、WanYou（视频）；可灵、Atlas Cloud、MartLLM、Atlara、OpenRouter、WanYou（图片）。

### 4.4 安全下载

所有第三方后端的结果都经 `layers/L3_visual/providers/safe_download.py` 下载：只允许 https、只允许公网地址、每次重定向重新检查、API Key 只发给服务商自己的域名、限制大小、校验 MP4 / 图片文件头。

### 4.5 可观测

- **trace_id 透传**：HTTP Header `X-Trace-Id` → Java MDC → Python `contextvars`（`core/trace_context.py`）
- **结构化日志**：`core/logging_setup.py` 统一 INFO 级别 + 滚动归档（`/app/data/logs/*.log`，10×50MB）
- **Langfuse 上报**：`@observe` 装饰器自动埋点 LLM 调用，输入 / 输出 / 耗时 / 成本可视化

### 4.6 任务执行

- **进程内后台任务**：飞书与网页触发的生成在 FastAPI 进程内运行，都经过 `services/generation/gate.py` 的生成队列（含带货视频）：
  - 全站同时最多跑 `GENERATION_CONCURRENCY` 个（默认 2），不能超过视频模型账号的并发上限；
  - 每个客户（工作区）最多占 `GENERATION_PER_WORKSPACE` 个（默认 1），一个客户排了很多项目时，后来的其他客户照样先上；
  - 其余先到先得。网页项目和带货作业的接口返回 `queue`（`waiting` / `running`、前面还有几个），页面显示「排队中 · 前面 N 个」；飞书排队时回一条消息；
  - 同一个项目（或飞书会话）同一时间只能有一个任务在排队或进行，重复提交返回 409；
  - 队列在进程内，重启后排队和进行中的任务按原有逻辑标记为「已中断」，可续跑。ARQ worker 是另一个进程，有自己的队列。
  - 每次生成的输出目录带随机后缀（`job_<时间>_<8 位随机>`），并发时互不覆盖。
- **ARQ + Redis**：批量生成、单段重生成、热搜抓取等排队任务由 worker 执行（`max_jobs=1`，单任务超时 30 分钟），定义在 `core/scheduler.py`。
- **进度推送**：网页项目用 SSE（`/api/v1/web/projects/{id}/events`），带货视频由前端轮询任务详情，飞书用消息推送。
- **零成本假管线**：`WEB_FAKE_PIPELINE=1` 时 LLM / 视频 / TTS 换成本地模拟，用 FFmpeg 合成可播放成片，用于本机演示和自动化测试，严禁在生产开启。

## 5. 数据持久化

主要表：

| 表 | 用途 |
|---|---|
| `plans` | 脚本方案、评估结果 |
| `storyboards` / `clips` / `frame_assets` | 分镜、段级数据（prompt / 状态 / 评分）、关键帧资产 |
| `generation_sessions` / `clip_review_events` | 端到端会话与逐段审核事件 |
| `web_projects` / `web_project_events` / `web_assets` | 网页工作台项目、事件流、成片与片段资产 |
| `workspaces` / `user_accounts` / `auth_sessions` | 客户工作区（含每月额度）、账号、登录会话 |
| `usage_charges` | 每月花费：付费生成的预占与结算 |
| `characters` | 用户自建角色（按工作区；真人角色带授权记录；软删除，老项目仍可按 key 找到） |
| `character_assets` | 角色参考图（上传 / 生成 / 示例角色导入） |
| `canvas_projects` / `canvas_nodes` / `canvas_edges` | 分镜画布 |
| `jobs` | ARQ 异步任务记录 |
| `llm_calls` / `billing_daily` | LLM 调用链路、按租户 / 日聚合的 token 与成本 |
| `trending_topics` | 热搜话题缓存 |
| `video_records` / `video_metrics` | 成片归档；发布数据快照（含平台、来源、平台标题、发布时间） |
| `creator_memories` | 从发布数据提炼的运营规律（审核通过后注入 prompt） |
| `skills` / `creative_skills` / `skill_versions` / `skill_runs` | Skill 模板与运行记录 |

带货视频任务不入库，状态存在 `output/ecommerce/<job_id>/`（`web_job.json`、`manifest.json`、`report.json`）；商品库和品牌包同样是文件（`output/products/`、`output/brand_kits/`）。这些文件里记着 `workspace_id`，没有这个字段的旧文件属于默认工作区。

完整 schema 见 `db/models.py` 与 `db/migrations/versions/`。

## 6. 配置体系

| 类别 | 位置 |
|---|---|
| 应用配置 | `config/settings.py`（Pydantic Settings，从 `.env` 加载；完整列表见 `.env.example`） |
| 风格模板 | `config/style_templates/*.yaml` |
| 镜头模板 | `config/shot_templates/*.yaml` |
| 角色 IP | 用户在网页「角色库」自建，存 `characters` + `character_assets`（`services/characters/store.py` 把它们装进 `character_manager` 的内存缓存，管线按原接口同步读取）；`config/characters.yaml` 的 4 个角色是只读示例，可复制后修改。真人角色上传本人授权后才能用于生成 |
| 场景预设 | `config/environments.yaml` |
| Skill | `config/skills/*.yaml` |
| 视觉后端 | `VISUAL_IMAGE_PROVIDER` / `VISUAL_VIDEO_PROVIDER` / `VIDEO_PROVIDER_FALLBACK` 及各后端密钥 |

## 7. 部署原则

- **代码变更必须重建镜像**：`docker compose build` 后再 `up -d --force-recreate --no-build`
- **数据库变更必须迁移**：`alembic upgrade head`，全新库可 `stamp head`
- **配置变更可热生效**：`.env` 修改后只需重建容器
- **不要使用 `docker compose restart`** 部署新代码 —— 它不重 build
- **CI**：`.github/workflows/tests.yml` 在每个 PR 和推送到 main 时跑后端测试（Python 3.11 / 3.12）与前端 `type-check`、`npm test`

## 8. 扩展点

| 想做 | 入口 |
|---|---|
| 接入新的视频 / 图片后端 | `layers/L3_visual/providers/`，步骤见 [`docs/adding-a-visual-backend.md`](docs/adding-a-visual-backend.md) |
| 接入新的 LLM 模型 | `integrations/llm_client.py` 或 Java 网关 `LlmRouter` |
| 接入新的 TTS | `layers/L4_audio/voiceover.py` 增加 provider |
| 增加新的视频风格 | `config/style_templates/` 新增 yaml |
| 增加新的 Skill | `config/skills/` 新增 yaml + `layers/L2_creative/creative_skills.py` 注册 |
| 自定义 Prompt 编排 | `layers/L2_creative/prompt_director/` |
| 自定义质量门控 | `layers/L3_visual/clip_consistency.py` 或 `layers/L5_postprod/av_sync_rescue.py` |
| 增加带货品类玩法 | `pipeline/ecommerce_video/playbooks.py` |
| 支持新平台的发布数据表 | `services/feedback/export_parser.py` 的 `COLUMN_ALIASES` |
| 新的网页页面 | `sl-vue/src/views/` + `sl-vue/src/router/index.ts`；接口加在 `api/`，并在 `main_v2.py` 注册 |
