# 第 W 轮（Web 工作台 MVP）实施报告

- **分支**：`feat/roundW-web-workbench`（基于第 0 轮重构分支 `refactor/round0-generation-service` 的 `8aad59d`）
- **目标**：在不接飞书的前提下，通过电脑浏览器完成「新建项目 → 写稿与方案选择 → 分镜编辑 → 逐段生成与实时进度 → 逐段审核（通过 / 重生 / 取消）→ 成片播放、下载与 1–10 打分」完整闭环，并保持现有飞书通道和黄金特征测试 100% 兼容。

---

## 一、步骤与提交清单

| 步骤 | 提交 | 核心内容 |
| --- | --- | --- |
| 1 | `f8b66c0` | 抽出共享并发闸门 `services/generation/gate.py`；将 `confirm_plan` 拆分为 `prepare_storyboard` + `start_generation`；新增 `update_shot`（含 P2 5s≤40 / 10s≤82 字数硬校验与 `Clip` 表同步） |
| 2 | `b6f810f` | 新增 `WebProject` / `WebProjectEvent` / `WebAsset` ORM 模型、Alembic `014_web_projects` 可逆迁移、以及 `WebNotifier` / `EventBroadcaster` / 进程重启 `interrupted` 标记 |
| 3 | `b053964` | 实现 `/api/v1/web/*` REST、SSE、鉴权、资产 Range 206 接口并挂载到 `main_v2.py`；`storyboard_api.py` 支持按 `Storyboard.id` 查询以兼容旧画布视图 |
| 4 | `4312d3f` | 实现 `services/generation/fakes.py` 本地假管线模式（`WEB_FAKE_PIPELINE=1`），通过 `ffmpeg` 合成真实可播放的 9:16 H.264/AAC MP4 与封面 JPG |
| 5 | `47d45a6` | 新增 `tests/test_web_api.py`（全流程、SSE 断线补发与 `Last-Event-ID`、鉴权与路径穿越防护、共享并发闸门 409、重启中断恢复与续跑）；同时加固 `WebNotifier` 文本脱敏防止服务器绝对路径泄露 |
| 6 | `8200c8e` | 在 `sl-vue/` 实现 Web 工作台前端（项目列表、新建项目、三栏工作台、选方案、分镜编辑与 P2 字数实时提示、复用 `ReviewOpsPanel` 逐段审核、成片播放/下载/1–10 评分、右侧实时消息流、默认 `VITE_USE_MOCK=false`） |
| 7 | `b596c59` | 新增 `useProjectEvents` SSE 重连与游标测试、`webProjectStore` 与 `StoryboardEditor` P2 字数上限前端单测，通过 `type-check`、`vitest` 与 `vite build` |
| 8 | 本提交 | 更新 `README.md` 与 `README.zh-CN.md` 的本机启动 Web 工作台说明，并提交本报告 |

---

## 二、后端接口清单（`/api/v1/web`）

| 方法 | 路径 | 鉴权 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/api/v1/web/options` | Bearer | 返回风格模板、角色、创作技能包、5 种写稿模式选项 |
| `POST` | `/api/v1/web/projects` | Bearer | 创建项目并后台启动写稿（并发闸门占用时返回 `409`） |
| `GET` | `/api/v1/web/projects` | Bearer | 按创建时间倒序返回项目摘要列表 |
| `GET` | `/api/v1/web/projects/{project_id}` | Bearer | 返回项目完整详情（方案、分镜、当前待审索引、成片信息、预估/已花费用、历史事件） |
| `POST` | `/api/v1/web/projects/{project_id}/plans/{choice}/select` | Bearer | 选用方案并同步准备分镜（`storyboard_ready`），并发占用返回 `409` |
| `PATCH` | `/api/v1/web/projects/{project_id}/shots/{index}` | Bearer | 编辑未生成分镜的口播、画面提示词、时长（5s/10s），超出 P2 字数上限返回 `400` |
| `POST` | `/api/v1/web/projects/{project_id}/generate` | Bearer | 返回 `202` 并后台启动第 1 段生成，并发占用返回 `409` |
| `POST` | `/api/v1/web/projects/{project_id}/clips/{index}/review` | Bearer | 返回 `202` 提交片段审核（`continue` / `regenerate` / `cancel`，支持 `note` 与 `hints`），并发占用返回 `409` |
| `POST` | `/api/v1/web/projects/{project_id}/resume` | Bearer | 仅允许 `interrupted` 状态项目从首个未锁定片段续跑，返回 `202` |
| `POST` | `/api/v1/web/projects/{project_id}/score` | Bearer | 提交成片 1–10 分评分（≥6 分按既有规则写入偏好库） |
| `GET` | `/api/v1/web/projects/{project_id}/events` | Bearer 或 `?token=` | SSE 实时事件流，支持 `Last-Event-ID` 与 `?after=` 断线补发、15s 心跳 |
| `GET` | `/api/v1/web/assets/{asset_id}` | Bearer 或 `?token=` | 不透明资产 ID 访问，严格限制在 `settings.output_dir` 内防路径穿越，支持 HTTP `Range`（`206 Partial Content`）与 `?download=1` |

---

## 三、验证结果

### 1. 后端测试与迁移
- **黄金特征测试（未修改任何期望值）**：`tests/test_generation_golden.py` — **4 passed**。
- **Web API 集成测试**：`tests/test_web_api.py` — **5 passed**（覆盖端到端全流程与 Range 206、SSE `?after=` / `Last-Event-ID` 断线补发、鉴权与路径穿越/DB 篡改防护、共享信号量 409、中断标记与续跑、零服务器路径泄露）。
- **全量后端测试**：`APP_LOG_DIR=/tmp/myaivideos_logs .venv/bin/python -m pytest -q` — **841 passed, 13 failed（全部为基线 `1dee31f` 既有失败，零新增回归）, 1 skipped**。
- **PostgreSQL 16 迁移往返验证**：针对本机 `postgresql+asyncpg://postgres:postgres@localhost:55432/myaivideos` 执行 `alembic downgrade -1`（`014 -> 013`）再 `alembic upgrade head`（`013 -> 014`）全部成功。
- **真实进程 HTTP + PostgreSQL 冒烟**：启动 `WEB_FAKE_PIPELINE=1 uvicorn main_v2:app --port 18000` 连接本机 PostgreSQL，完成 `options -> create -> select -> edit shot -> generate -> review continue × 2 -> completed -> Range 206 (128B) -> score=9` 全链路验证，同时验证旧接口 `/api/v1/storyboards/{storyboard_id}` 可直接打开 Web 项目的分镜。

### 2. 前端类型检查、单测与构建
- `cd sl-vue && npm run type-check`：`vue-tsc --noEmit` 零错误。
- `cd sl-vue && npm test`：**5 个测试文件、21 条用例全部通过**（含既有 16 条与新增 5 条 SSE / Pinia Store / StoryboardEditor 单测）。
- `cd sl-vue && npm run build`：`vue-tsc -b && vite build` 成功产出 `dist/`。
- 截图：本次在终端环境中完成了真实进程 HTTP + PostgreSQL 冒烟与 Vite 生产构建验证，未额外保存浏览器 UI 截图。

---

## 四、与任务书不一致的地方及理由

1. **迁移 `014` 额外新增 `web_assets` 表**：任务书仅列出了 `web_projects` 和 `web_project_events` 两张表。为满足「严禁向浏览器暴露服务器真实绝对路径」且在进程重启后资产链接依然有效，我们在迁移 `014` 中增加了轻量的 `web_assets` 映射表（`asset_id -> rel_path` + `kind` + `mime_type`），`downgrade()` 会按外键顺序一并清理。
2. **`WebNotifier` 增加文本路径脱敏**：`orchestrator.py` 在成片回执文本里会附带本地输出文件路径（飞书通道与黄金测试依赖该文案）。为了不修改 `orchestrator.py` 的文案和黄金测试，同时确保 Web API 与 SSE 载荷不泄露服务器文件系统路径，在 `WebNotifier.send_text` / `send_long` 出口处将 `output_dir` 绝对路径前缀替换为文件名。
3. **`main_v2.py` 容错 Redis 不可用**：为确保本机只起 PostgreSQL + `WEB_FAKE_PIPELINE=1` 时后端可以顺利启动，将 `lifespan` 中 Redis 连接失败降级为 warning（跳过热搜队列入队，不影响 Web 工作台本地运行）。

---

## 五、遗留与待后续轮次跟进事项

1. **自动定时任务在逐段审核模式下的暂停问题**：沿用第 0 轮报告记录，仍留待第 1 轮处理，本轮未触碰 `layers/*` 算法或调度逻辑。
2. **多进程 / 多 Worker 部署下的 SSE 广播与并发闸门**：当前 `InProcessEventBroadcaster` 与 `asyncio.Semaphore(1)` 均为单进程实现（已预留 `EventBroadcaster` Protocol 抽象），后续多实例水平扩展时可替换为 Redis Pub/Sub 与分布式锁。
3. **成片质量与后期管线优化（BGM / 字幕烧录 / xfade 转场 / 角色参考图）**：按任务书边界本轮未改动，留待第 1 轮专项优化。
4. **旧测试集基线 13 条既有失败**（`test_image_to_video_tail.py` 等）：属于 `main` 基线遗留，与第 0 轮及第 W 轮改动无关。

---

## 六、返修记录（对照验收清单第 1–8 条）

| 序号 | 提交 | 返修内容与验证 |
| --- | --- | --- |
| 1 | `9d8b753` | 对齐前端 [web.ts](file:///Users/Admin/Projects/ai-shortVideo-pipeline/sl-vue/src/types/web.ts) 与 [NewProjectView.vue](file:///Users/Admin/Projects/ai-shortVideo-pipeline/sl-vue/src/views/NewProjectView.vue) 到后端 `/options` 的 `{value, label, description}` 结构并在下拉框下方展示选项说明；核查其余 `/api/v1/web/*` 接口字段均一致；新增真实 JSON fixture [web_options_fixture.json](file:///Users/Admin/Projects/ai-shortVideo-pipeline/sl-vue/src/fixtures/web_options_fixture.json) 与前后端契约测试（`test_options_response_contract`、`web_options_contract.spec.ts`） |
| 2 | `6653cd3` | 抽出公共 [time.ts](file:///Users/Admin/Projects/ai-shortVideo-pipeline/sl-vue/src/utils/time.ts)（`parseIsoDate` / `formatTime`），正确兼容带时区偏移（`+00:00` / `+08:00`）、带 `Z` 与无时区 ISO 字符串，统一接入 `MessageFeed.vue`、`ProjectListView.vue`、`SessionTimeline.vue` 并补齐单测 [time_utils.spec.ts](file:///Users/Admin/Projects/ai-shortVideo-pipeline/sl-vue/src/__tests__/time_utils.spec.ts) |
| 3 | `d7f2a21` | 将 [WorkbenchView.vue](file:///Users/Admin/Projects/ai-shortVideo-pipeline/sl-vue/src/views/WorkbenchView.vue) 中的 `sseController` 改为 `shallowRef`，并将 `open` 状态文案统一为「已连接」；新增 [workbench_sse_status.spec.ts](file:///Users/Admin/Projects/ai-shortVideo-pipeline/sl-vue/src/__tests__/workbench_sse_status.spec.ts) 断言触发 `EventSource.onopen` 后界面立即显示「已连接」 |
| 4 | `20aece1` | 新增后端片段状态枚举 [clip_status.py](file:///Users/Admin/Projects/ai-shortVideo-pipeline/services/generation/clip_status.py)，在 `orchestrator.py` 生成开始与生成待审时分别更新 `Clip` 与会话状态为 `in_progress` / `waiting_review`；前端 `CLIP_STATUS_LABELS`、`ClipReviewStage.vue`、`StatusBadge.vue`、`ReviewOpsPanel.vue` 统一映射为中文（待生成 / 生成中 / 待审核 / 需重审 / 已通过 / 已取消 / 失败），并新增前后端枚举 1:1 一致性测试 `test_clip_status_enum_matches_frontend` |
| 5 | `6e63c36` | 统一旧画布 / 网格 / 详情视图及侧栏为暗色主题；`api/storyboard_api.py` 将本地缩略图/视频路径重写为 `/api/v1/web/assets/{asset_id}`（`ClipCard.vue` 增加视频首帧兜底防破图）；`persistence.py` 与 `storyboard_api.py` 补齐 `cost_breakdown.regen_total` 重生成费用；新增只读接口 `GET /api/v1/storyboards/{plan_id}/events` 并接入 `useEventsStore` 展示真实 `ClipReviewEvent` 审核轨迹 |
| 6 | `2cb0be8` | 在 [web_notifier.py](file:///Users/Admin/Projects/ai-shortVideo-pipeline/services/generation/web_notifier.py) 的 `_sanitize_text_for_web`（覆盖 `send_text` / `send_long` / `send_file` caption）将飞书专用操作提示适配为网页版指引，保持 `orchestrator.py` 飞书文案与 `tests/test_generation_golden.py` 零改动，并在 `test_web_api.py` 断言网页响应中不含飞书专用提示词 |
| 7 | `f193e75` | 为 [ReviewOpsPanel.vue](file:///Users/Admin/Projects/ai-shortVideo-pipeline/sl-vue/src/components/clip/ReviewOpsPanel.vue) 新增 `theme="dark"` 暗色变体（默认保留 `light` 兼容旧调用），在 `ClipReviewStage.vue` 与 `ClipDetailView.vue` 中启用并补齐单测 |
| 8 | `ef051b4` | 加固 [web_api.py](file:///Users/Admin/Projects/ai-shortVideo-pipeline/api/web_api.py)：未配置 `WEB_ACCESS_TOKEN` 时仅放行本机回环地址（`127.0.0.1` / `::1`，同时校验 `X-Forwarded-For` 首跳），非回环请求一律返回 `401` 并给出明确中文提示；在 `sl-vue/.env.example`、`README.md`、`README.zh-CN.md` 中明确标注 `VITE_WEB_ACCESS_TOKEN` 仅限本机开发，生产环境应通过页面右上角「访问令牌」按钮存于浏览器本地 |

### 返修后全量验证结果

- **后端全量测试**：`APP_LOG_DIR=/tmp/myaivideos_logs .venv/bin/python -m pytest -q` — **844 passed, 13 failed（全部为基线既有失败，零新增回归）, 1 skipped**；`tests/test_generation_golden.py` 4/4 通过且零修改。
- **前端校验与构建**：`cd sl-vue && npm run type-check && npm test && npm run build` — `vue-tsc --noEmit` 零错误，**8 个测试文件、29 条用例全通过**，`vite build` 正常产出 `dist/`。
