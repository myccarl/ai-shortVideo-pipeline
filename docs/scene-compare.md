# 场景与成片并排对比（阶段 5e）

## 启用方式

沿用创作模式开关。在隔离环境的 FastAPI 进程中设置以下变量并执行 `alembic upgrade head`（确认迁移到 `028`）：

```sh
export SCENE_GRAPH_WORKSPACES=default
export SCENE_STUDIO_WORKSPACES=default
```

读取对比和保存人工决策**不依赖** `SCENE_RENDER_WORKSPACES` 或 `WEB_FAKE_PIPELINE`，因此在停用生成入口后仍可只读对比历史分支。仅在需要离线生成候选视频或查看模拟增量报价时额外开启 `WEB_FAKE_PIPELINE=1` 与 `SCENE_RENDER_WORKSPACES=default`。真实原生整场购买保持关闭（未实测）。

## 在画布使用

1. 打开项目画布进入「创作模式」，点击顶栏「并排对比」。
2. 选择对比层级（**场景级**或**完整成片级**）、左右分支与固定修订；点击「⇄ 互换」可交换左右展示顺序并重新计算 `presentation_id`。
3. 使用统一播放控制条同步播放/暂停（`Space`）、回到起点（`0` / `Home`）、按时间定位（滑块或 `←`/`→`）、单侧试听（`L` 左侧 / `R` 右侧 / `M` 静音）。短片播完停在末帧，长片继续，不变速拉伸。
4. 整场内部镜头边界标注为**估算边界**，不是独立视频文件，也不可作为精确裁切点。
5. 核对两侧分支、修订、实际版本、模型、方式、计划/实测时长、复用项、已付成本、增量报价、确认最高金额、结算、用量实测覆盖率和未核实项。严格区分模拟、估算和实测；无法核实的费用显示为「待核实」，不会显示成 `¥0.00`。
6. 人工逐项核对 7 个维度（商品准确性、主体一致性、动作顺序、镜头覆盖、连贯性、音画同步、可发布性），选择左侧、右侧或均不采用；标记异常或选择均不采用时须填写异常说明。
7. 保存决策为追加记录（`¥0.00`），不会自动改变工作台当前方案，不进入 4b 盲选一致率分母，也不触发 4d 自动通过。需要切换工作台当前方案时，点击「免费设为工作台当前方案」（仅切换已有分支选择；重合成仍须单独报价确认）。

## 接口说明

统一前缀为 `/api/v1/web/projects/{project_id}`，工作区从鉴权上下文读取。

| 方法 | 路径 | 行为 |
| --- | --- | --- |
| GET | `/comparisons` | 严格只读。支持 `scope`（`scene`/`final`）、`scene_id`、`left_branch_id`、`left_revision`、`right_branch_id`、`right_revision`。无副作用，不扣费、不写入 4b/4d |
| POST | `/comparisons/decisions` | 追加保存人工决策。校验 `request_id` 幂等性、`presentation_id`、`comparison_hash`、可选 `expected_*_head` 与 `*_asset_ids`、7 项核对维度及可用性；拒绝跨工作区、跨项目和伪造版本 |

## 可重复演示项目（隔离环境）

在空白隔离 PostgreSQL 和独立输出目录中执行：

```sh
export DATABASE_URL=postgresql+asyncpg://postgres:postgres@127.0.0.1:55433/scene5e
export OUTPUT_DIR=/tmp/out5e
export WEB_FAKE_PIPELINE=1
export SCENE_GRAPH_WORKSPACES=default
export SCENE_STUDIO_WORKSPACES=default
export SCENE_RENDER_WORKSPACES=default
export PROJECT_BUDGET_CNY=200

python -m alembic upgrade head
python -m scripts.scene_compare_demo CUP5EDEMO
```

## 停用与回退

- 先清空 `SCENE_RENDER_WORKSPACES`，再按需清空 `SCENE_STUDIO_WORKSPACES` 与 `SCENE_GRAPH_WORKSPACES` 并重启。历史成片与对比记录仍保留在库中。
- `alembic downgrade 027` 会删除 `scene_comparisons` 表及其追加记录，执行前请先备份数据库并在隔离副本演练。
