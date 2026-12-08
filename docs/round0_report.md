# 第 0 轮重构报告：生成编排服务化与渠道解耦

- **分支**：`refactor/round0-generation-service`（基于 `main` `1dee31f`）
- **目标**：把视频生成编排从 `api/webhooks.py` 抽离为与渠道无关的 `services/generation/` 服务层，去掉全局内存状态，接入 `Storyboard` / `Clip` 非阻断入库，并保持飞书端使用行为完全不变。

---

## 一、新的模块结构图

```text
api/
  webhooks.py                # 582 行（原 2733 行）：飞书 webhook 薄适配层，仅解析事件、路由指令、调用 orchestrator
  feishu_ops.py              # 289 行：飞书运维类指令（热搜 / 批量 / 定时 / 数据录入 / 爆款裂变 / 记忆提炼与通过）

services/
  generation/
    __init__.py              # 包统一导出
    notifier.py              # Notifier 协议（send_text / send_long / send_file / emit_progress）
                             # + FeishuNotifier（包装 integrations.feishu）
                             # + RecordingNotifier（测试用内存记录器）
    state.py                 # ConversationStateStore：按 conversation_id 持久化的会话状态与偏好
                             # 取代原 _session_store 与 _current_style / _current_character / _current_skill
    orchestrator.py          # GenerationOrchestrator：与渠道无关的四段生成编排（写稿 → 确认 → 逐段审核 → 后期）
                             # 零 feishu 引用，所有出站消息走 Notifier
    persistence.py           # GenerationPersistence：Storyboard / Clip / GenerationSession / ClipReviewEvent 非阻断入库
    formatting.py            # 渠道中立的格式化桥接层（转调既有 layer 格式化函数，保持文案完全一致）

db/
  models.py                  # 新增 ConversationState ORM 模型（表 conversation_states）
  migrations/versions/
    013_conversation_states.py  # 新增 013 迁移（向后兼容，仅新建表）

tests/
  test_generation_golden.py       # 3 条飞书主流程 + 裸指令审核特征基准测试（重构前录制并全程回归）
  test_generation_notifier.py     # Notifier 协议、FeishuNotifier、RecordingNotifier 单测
  test_generation_state.py        # 多会话隔离、模拟重启持久化（含 CaptionItem/RhythmPlan 序列化）、013 迁移链单测
  test_generation_orchestrator.py # 无飞书依赖的端到端编排测试与零 feishu 字符串断言
  test_generation_persistence.py  # Storyboard/Clip 完整状态机入库、重生成计数、取消状态及 DB 故障非阻断验证
```

### 调用链路

```mermaid
flowchart LR
    Feishu["Feishu Webhook<br/>api/webhooks.py"] -->|"chat_id + FeishuNotifier"| Orch["GenerationOrchestrator<br/>services/generation/orchestrator.py"]
    Web["Web Workbench (第 W 轮)<br/>REST + SSE Adapter"] -.->|"project_id + SSENotifier"| Orch
    Orch --> Notifier["Notifier Protocol<br/>notifier.py"]
    Orch --> State["ConversationStateStore<br/>state.py"]
    Orch --> Persist["GenerationPersistence<br/>persistence.py"]
    State --> PG[("PostgreSQL<br/>conversation_states")]
    Persist --> PG2[("PostgreSQL<br/>storyboards / clips /<br/>generation_sessions / clip_review_events")]
```

---

## 二、迁移说明

1. **新增迁移**：`db/migrations/versions/013_conversation_states.py`（`revision = "013"`，`down_revision = "012"`）。
2. **变更内容**：仅新建 `conversation_states` 表，不修改、不删除任何既有表和列，完全向后兼容：
   - `conversation_id VARCHAR(128) PRIMARY KEY`（飞书端存 `chat_id`，Web 端后续存 `project_id`）
   - `style_name VARCHAR(64) NOT NULL DEFAULT 'hot_news_commentary'`
   - `character_key VARCHAR(64) NOT NULL DEFAULT ''`
   - `skill_id VARCHAR(64) NOT NULL DEFAULT ''`
   - `payload JSONB NOT NULL DEFAULT '{}'::jsonb`（存脚本、评估方案、`pending_visual_clip_review`、`generation_session_id`、`storyboard_id` 等；内含 `CaptionItem`、`RhythmPlan`、`AttentionPoint` 的显式 JSON 编解码，保证服务重启后可无缝继续逐段审核）
   - `created_at` / `updated_at` (`TIMESTAMPTZ DEFAULT now()`)
3. **验证情况**：
   - 已通过 `alembic upgrade 012:013 --sql` 离线验证 PostgreSQL DDL 生成及 `012 -> 013` 单头迁移链（见 `test_generation_state.py::test_migration_013_revision_chain`）。
   - 本机执行环境未启动 Docker Desktop / 本地 PostgreSQL，尚未在实时 PG 实例上运行在线 `alembic upgrade head`；部署或本地启动 `docker compose up -d postgres` 后执行 `alembic upgrade head` 即可无痛升级。
4. **回滚方式**：`alembic downgrade 012`（仅删除 `conversation_states` 表）。
5. **非阻断策略**：
   - `ConversationStateStore` 在数据库不可用时会记录 warning 并降级到进程内兜底缓存；数据库恢复后正常读写 PG。
   - `GenerationPersistence` 中所有 `Storyboard` / `Clip` / `GenerationSession` / `ClipReviewEvent` 读写均被异常保护，失败仅记日志，绝不阻断视频生成。
   - `Storyboard.plan_id` 存在外键指向 `plans.id`（`String(8)`），入库前会先核验 `plans` 表记录是否存在；不存在时 `plan_id` 置空并将外部方案标识记入 `storyboard.metadata["plan_ref"]`，避免外键冲突。

---

## 三、和目标结构不一致的地方及理由

| 差异点 | 实际实现 | 理由 |
|---|---|---|
| 新增 `services/generation/formatting.py` | 仅 22 行，桥接 `format_plan_for_feishu`、`AvSyncReport.to_feishu_line()`、`ScoreOutcome.to_feishu_line()` | 约束要求不改 `layers/*` 算法逻辑且 `services/generation/orchestrator.py` 不得出现任何 `feishu` 字样；通过极薄桥接文件既满足零 `feishu` 耦合，又保证文案逐字不变 |
| 新增 `api/feishu_ops.py` | 289 行，承载飞书专属运维指令（热搜、批量、定时、数据录入、爆款裂变、记忆提炼/通过） | 这些指令强耦合飞书交互和运营流程，不属于视频生成编排；将其从 `api/webhooks.py` 拆出后，`api/webhooks.py` 精简到 582 行（远低于 800 行目标），职责更清晰 |
| `tests/test_phase4.py` 与 `tests/test_creative_skills.py` 小幅适配 | 将原直接读取私有全局变量 `_current_style` / `_current_skill` / `_session_store` 和 `webhooks.send_text` 的 3 个测试改为对接 `DEFAULT_STYLE`、`ConversationStateStore` 和 `RecordingNotifier` | 第 4 步已彻底移除 `api/` 和 `services/` 下的 4 个全局状态符号，旧测试直接依赖这些已删除的私有符号 |

---

## 四、遗留问题清单

以下问题均为重构前既有问题，按本轮约束未顺手改动，集中记录供后续轮次处理：

1. **飞书逐段审核的纯数字指令路由冲突（`api/webhooks.py`）**：
   - 当前 `_handle_light_command` 在 `pending_visual_clip_review` 检查之前执行，其中 `if text.isdigit() and 1 <= int(text) <= 30:` 会把用户在逐段审核时直接回复的纯数字 `"1"` / `"3"` 抢先路由给 `_handle_topic_select`，导致用户通过 HTTP Webhook 只能回复 `"1.继续"` / `"3.取消"`（提示文案里的格式）或 `"2 重新生成: ..."` 才能进入审核逻辑。建议第 1 轮或第 5 轮调整判断顺序（当存在 `pending_visual_clip_review` 时优先走审核）。
2. **既有 13 个历史测试在基线 `1dee31f` 即处于失败状态**：
   - 运行环境需设置 `APP_LOG_DIR=/tmp/myaivideos_logs`（`core/logging_setup.py` 默认写 `/app/data/logs`，在 macOS 只读根文件系统上无权限，导致导入 `core.scheduler` 时收集失败）。
   - 基线 814 passed / 13 failed，本轮结束后为 **829 passed / 13 failed**（新增 15 项测试全通，零新增回归）：
     - `tests/test_image_to_video_tail.py`（2 项）：`extract_last_frame` 已改为 `sseof_update` 策略优先，旧测试仍断言首条命令为 `ffprobe`。
     - `tests/test_phase1.py`（2 项）：`TestSettings::test_defaults`、`TestProjectStructure::test_init_files_exist` 与当前目录/配置演进不一致。
     - `tests/test_phase2.py`（1 项）：`test_voiceover_request_payload` 导入已移除的 `_build_request_payload`。
     - `tests/test_phase3.py`（4 项）：`test_plan_creation`、`test_scheduler_import`、`test_analyzer_import`、`test_webhook_help_includes_phase3` 为早期 Phase 3 遗留断言。
     - `tests/test_phase3_5.py`（1 项）：`test_all_templates_have_operators`（Phase 4 模板已将 `operators` 置空）。
     - `tests/test_phase6.py`（1 项）：`test_cron_jobs_configured`（`core/scheduler.py` 中 `cron_jobs` 当前被注释暂停）。
     - `tests/test_product_video.py`（1 项）：`test_end_to_end_with_mocks` 在未安装 ffmpeg 或当前 mock 下抛 `RuntimeError`。
     - `tests/test_sprint3.py`（1 项）：`test_video_generation_prompts_are_sanitized` 中 `"AI"` 被替换为 `"ai concept"` 仍包含 `" ai "` 子串。
3. **本轮有意保留的既有质量/并发短板（按计划交由后续轮次）**：
   - 全局 `asyncio.Semaphore(1)` 串行锁（第 5 轮改按用户/项目排队）。
   - 字幕默认关闭与均分时间戳、BGM/SFX 缺失静默跳过、`-c copy` 硬拼、`lobster_visual` 只看第 1 段、参考图第 2 段起不生效（均为第 1 轮修复范围）。
   - `run_auto_video_job` 在调用 `confirm_plan` 生成第 1 段后即停在逐段审核态，尚未提供全自动免审核开关（待后续按需补齐）。

---

## 五、给第 W 轮（Web 工作台）准备好的 Orchestrator 接口列表

Web 端只需实现一个基于 SSE / Redis PubSub 的 `Notifier`（实现 `send_text` / `send_long` / `send_file` / `emit_progress`），并以 `project_id` 作为 `conversation_id` 实例化 `GenerationOrchestrator(notifier=sse_notifier)` 即可直接复用整条生成链路：

| 接口方法 | 签名 | 作用与返回值 |
|---|---|---|
| `get_state` | `async get_state(conversation_id: str) -> ConversationData` | 读取项目当前偏好（`style_name` / `character_key` / `skill_id`）及持久化会话上下文（`evaluation`、`storyboard_id`、`pending_visual_clip_review`、`last_video_id` 等） |
| `set_style` | `async set_style(conversation_id: str, style_name: str) -> StyleTemplate` | 校验并持久化当前项目的风格模板 |
| `set_character` | `async set_character(conversation_id: str, character_name: str)` | 校验并持久化当前项目的角色 IP |
| `set_skill` | `async set_skill(conversation_id: str, skill_name: str)` | 校验并持久化当前项目的创作 Skill 及关联默认风格/参数 |
| `start_script` | `async start_script(conversation_id: str, mode: str, user_input: str, *, style_name: str \| None = None, vertical_key: str \| None = None) -> dict \| None` | 触发写稿与评估链；`mode` 支持 `vertical` / `creative` / `reference` / `baogai` / `rewrite` / `rewrite_vlm`；返回 `evaluation`（含 `plans` 列表），被内容安全拦截时返回 `None` |
| `start_script_from_video` | `async start_script_from_video(conversation_id: str, video_path: str, *, source_label: str = "（上传视频）", theme: str = "上传视频", style_name: str \| None = None) -> dict \| None` | 对 Web 端上传的本地视频执行 VLM + 音频分析并产出改编方案 |
| `confirm_plan` | `async confirm_plan(conversation_id: str, choice: int = 1) -> dict \| None` | 确认指定方案：生成视觉提示词、执行 P3 时长规划与锚点提取、写入 `Storyboard` 及初始 `Clip` 行、启动第 1 段视频生成，返回 `review_state`（含 `storyboard_id`） |
| `generate_next_clip` | `async generate_next_clip(conversation_id: str, review: dict, *, start_index: int = 0) -> None` | 生成指定下标片段、更新 `Clip` 表记录、保存待审核状态并推送预览与进度事件 |
| `review_clip` | `async review_clip(conversation_id: str, action: str, note: str = "", *, hints: list[str] \| None = None) -> bool` | Web 端结构化片段审核入口：`action` 为 `"continue"` / `"regenerate"` / `"cancel"`；自动更新 `Clip` 状态/重生成次数/尾帧地址、写 `ClipReviewEvent`、触发下一段或自动进入 `finalize` |
| `review_clip_from_text` | `async review_clip_from_text(conversation_id: str, text: str) -> bool` | 面向聊天渠道的文本审核封装（解析 `1.继续` / `2.重新生成: ...` / `3.取消` 后委托给 `review_clip`） |
| `finalize` | `async finalize(conversation_id: str, review: dict \| None = None) -> dict \| None` | 执行后期全流程（拼接 → TTS → SFX/BGM → 混音 → 音画同步/自动救援 → 字幕 → 封面 → 压缩 → 节奏 → 质量关卡 → VL 质检 → 运营文案 → 落库 `VideoRecord` → 完成 `Storyboard` 与 `GenerationSession`），返回 `{"video_id", "video_path", "cover_path", "title", "tags"}` |
| `submit_final_score` | `async submit_final_score(conversation_id: str, score: int) -> ScoreOutcome \| None` | 提交 1–10 分成片评分（>=6 分自动写入 `CreatorMemory` 偏好库） |
| `run_auto_job` | `async run_auto_job(conversation_id: str, theme: str, *, style_name: str = "hot_news_commentary", choice_idx: int = 1, source: str = "auto") -> dict` | 批处理/定时任务自动入口 |

### 结构化进度事件（`Notifier.emit_progress`）

Web 工作台可通过 `emit_progress(conversation_id, stage, progress, message, data)` 直接驱动实时进度条：
- `stage="script"`（10% → 100%）：写稿与评估完成
- `stage="confirm"`（15%）：方案确认启动
- `stage="clip"`（20%–70%）：每段片段生成完成，`data` 携带 `clip_index` / `clip_no` / `clip_path`
- `stage="postprod"`（75%）：进入配音与后期包装
- `stage="completed"`（100%）：成片就绪，`data` 携带 `video_id` / `video_path` / `cover_path`
- `stage="cancelled"`（100%）：用户取消生成

---

## 六、提交记录与验收核对

- **分支**：`refactor/round0-generation-service`（未合并、未推送至 `main`，未提交 `docs/handoff/`）
- **关键核对结果**：
  - `wc -l api/webhooks.py`：`586` 行（目标 < 800）
  - `grep -nE "_session_store|_current_style|_current_character|_current_skill" -r api services`：空
  - `grep -n "feishu" services/generation/orchestrator.py`：空
  - 全量测试：`835 passed, 1 skipped, 13 failed`（13 项失败与基线 `1dee31f` 完全一致，1 项 skipped 为未设 `DATABASE_URL` 时的 `@pytest.mark.pg` 用例）
  - 真实 PostgreSQL 并发写测试（`DATABASE_URL=postgresql+asyncpg://postgres:postgres@localhost:55432/myaivideos pytest -q -m pg`）：`1 passed`

---

## 七、行为变化

本轮在保持飞书端核心交互文案与消息顺序不变的前提下，因“全局变量改按会话持久化”和“接入真实 Storyboard/Clip 入库”引入了以下 4 处用户可见或下游可观测的行为变化，由用户确认是否接受：

1. **风格、角色、Skill 由进程级全局改为按会话（`conversation_id`）隔离**：
   - 私聊里切换风格/角色/Skill 不再影响群聊或其他会话；
   - 发送「风格」指令时，列表里 `>` 标出的“当前风格”只反映当前聊天的设置，而非所有聊天最后一次切换的全局值；
   - 直接上传视频到聊天走 VLM 改编时，使用的是当前会话的风格，而非全局 `_current_style`。
2. **「解说 X」→ 改风格 →「任务 Y」的风格生效顺序变化**：
   - 旧代码里「解说 X」把 `style_name="hot_news_commentary"` 写进会话字典，而「风格 <新风格>」只改全局变量 `_current_style`、未改会话字典，导致后续「任务 Y」仍优先读取会话里的 `hot_news_commentary`；
   - 改造后「风格 <新风格>」直接更新当前会话的 `style_name`，因此「解说 X」→ 改风格 →「任务 Y」会按用户新切换的风格写稿。
3. **`generate_clip` 的 `storyboard_id` 与 `lock_storyboard` 写入值变更**：
   - 旧代码未持久化 `Storyboard` 表，传给 `generate_clip(..., storyboard_id=...)` 与 `GenerationSession.locked_storyboard_id` 的是 `plan.get("plan_id")` 或临时拼接的 `plan_<ts>`；
   - 改造后确认方案时会先在 `storyboards` 表落库，传给 `generate_clip`（`orchestrator.py`）和写入 `lock_storyboard` 的值改为新建 `Storyboard.id`（16 位主键，若数据库写入失败才回退旧值）。
4. **片段「重新生成」失败时的会话状态语义变化**：
   - 旧代码通过修改内存字典引用原地更新 `current_clip`（`status="dirty"`、`regen_count += 1`、向 prompt 追加 `user revision: ...`），即便随后 `generate_clip` 抛错失败，内存中的修改仍残留；
   - 改造后会话状态通过 `ConversationStateStore` 持久化，仅在 `generate_clip` 成功后才把新的 `pending_visual_clip_review` 写回会话表，因此重生成调用本身失败时，会话层不会残留未完成的 `dirty` / `regen_count` / revision 修改（`Clip` 表已先记录 `dirty` 与 `regen_count`，便于排查）。

---

## 八、返修记录

按 `docs/handoff/round0_fixes.md`（1–5 条）在 `refactor/round0-generation-service` 逐条返修并独立提交：

| 条目 | Commit | 修改摘要与验证 |
|---|---|---|
| 1. Worker 与 webhook 会话状态隔离 | `cf9fe8d` | 新增 `RoutedNotifier`；`run_auto_job` / `run_auto_video_job` / `task_generate_video` 使用隔离状态键 `{cid}#job:{job_id}`（初始 `style_name=入队参数`、`character_key=""`、`skill_id=""`），出站消息与 `GenerationSession`/`VideoRecord` 归属仍指向原 `cid`。新增 `tests/test_generation_auto_isolation.py` 覆盖批量双任务 + 用户后续「解说」「确认 1」无污染。 |
| 2. 会话状态并发安全写入 | `0f595c1` | `ConversationStateStore.save` 在 PostgreSQL 上改用单条原子 `INSERT ... ON CONFLICT (conversation_id) DO UPDATE` + `jsonb ||` 合并；`pop_keys` 与非 PG 路径加 `SELECT ... FOR UPDATE` 与主键冲突 3 次重试；写前做 `json.dumps(..., allow_nan=False)` 强校验，不可序列化直接抛错。新增 `pg` marker（`tests/conftest.py`）及真实 PostgreSQL 并发写测试，在本机 `localhost:55432`（PostgreSQL 16.16）运行 `pytest -q -m pg` 通过。 |
| 3. DB 超时与 webhook 快速返回 | `ffbf9b5` | `db/connection.py` 引擎增加 `connect_args={"timeout": 5}`；`state.py`（1.2s）与 `persistence.py`（3.0s）每次数据库调用均包上 `asyncio.wait_for`，超时降级兜底并记 warning；`api/webhooks.py` 去掉热路径第二次重复 `_state_store.get(cid)`，并将 `runtime_set` 与评分写入放入 `BackgroundTasks`（重活如写稿/确认/审核/视频分析均已在 `BackgroundTasks` 中异步执行）。新增 `tests/test_generation_timeouts.py` 验证 10 秒卡死 session factory 下 webhook 在 2 秒内返回。 |
| 5. 兜底缓存 LRU 上限与单测 DB 隔离 | `c60cfcb` | `ConversationStateStore` 兜底缓存改为 `OrderedDict` LRU，默认上限 1000 条并补充淘汰单测；`tests/test_creative_skills.py` 为 `ConversationStateStore` 注入离线测试 `session_factory`，避免本机有 PG 时写入开发库（`tests/test_phase4.py` 未实例化 `ConversationStateStore`）。 |
| 4. 行为变化与返修记录文档 | 本次提交 | 在本报告补充「七、行为变化」与「八、返修记录」。 |
