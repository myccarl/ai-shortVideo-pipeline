# 场景双路径报价、执行与合成

## 隔离环境

使用独立的 PostgreSQL 和输出目录，安装 FFmpeg、FFprobe 和中文字体。执行 `python -m alembic upgrade head`，确认已到当前版本（订单表始于 `026`，分支状态列始于 `027`）。场景模拟会写入测试工作区的真实额度表，请勿接入生产数据。以下示例仅用于本地测试服务。

```sh
export WEB_FAKE_PIPELINE=1
export SCENE_GRAPH_WORKSPACES=default
export SCENE_RENDER_WORKSPACES=default
```

两个工作区名单默认都为空。重启服务后，只有同时命中两个名单并启用模拟管线时才可报价和提交。生成与评审使用本地模拟器，配音为模拟音，合成和时长检查使用真实 FFmpeg 和 FFprobe。报价使用模拟费率，不可据此估算真实整场采购价格。没有付费供应商入口。

## 在画布操作

1. 打开有逐镜快照的项目，在「场景编排」中[建立基线和分组](scene-graph.md)。面板操作基线，可在[创作模式](scene-studio.md)中从指定修订派生另一路方案。
2. 选择场景、生成范围和场间转场，点击「逐镜与整场报价」。仅更新过期时可以复用有效的已选版本。新出一版时按当前输入另生成候选。检查手选首帧、接续尾帧、复用素材、分项上限、历史投入和预留。
3. 每次只确认一路，按项目串行执行。两路合计仅供判断预算。第一路完成后再报价第二路，以计入可复用的首帧和检查。整场只提交一次视频任务，要求 2–6 镜、合计 3–15 秒，内部不能指定另一张手选首帧。两路都关闭原生音频、自动补拍与自动重试。
4. 查看订单动作回执和预览，点击「免费选用」生成新修订。相同输入可在已完成的候选间切换。只切换版本不购买视频。输入发生变化后，先恢复原输入，或重新报价。普通项目的成片和审核记录独立保存。
5. 每个场景都已选用有效素材后，单独点击「当前编排合成报价」再确认。整场素材入片一次。字幕和配音按镜头的计划时长占比分配到实测时长，整场内部时间只作估计。硬切或场间淡入淡出均不缩短时间线。支持 libass 时烧录字幕，否则封装 mov_text 字幕轨。时长偏差超过 0.15 秒时拒绝选用，保留可用的预览和错误。
6. 合成完成后需再次免费选用才会更新分支成片。不会自动替换主项目成片。

## 接口与恢复

以下路径均相对于 `/api/v1/web/projects/{project_id}`，工作区来自鉴权上下文。请求不得指定文件路径。

| 接口 | 行为 |
| --- | --- |
| POST `/branches/{bid}/scenes/{sid}/quote` | 传入 `revision`、`scope`（refresh 或 new）、`transition`（cut 或 fade），分别返回逐镜、整场报价或不可用原因 |
| POST `/branches/{bid}/compose/quote` | 同上，检查当前分支全部素材，生成独立合成报价 |
| POST `/branches/{bid}/renders` 或 `/branches/{bid}/compose` | 原样回传报价的 revision、scope、transition、scene_id、mode、quote_id、version、input_hash，附 request_id 和 maximum_cny。合成时 scene_id 为 null |
| GET `/branches/{bid}/renders` 和 `/renders/{id}` | 分支最近 50 单和单笔详情，含报价、动作、回执及结算。订单事件带分支、修订、任务和递增序号，面板轮询快照 |
| POST `/renders/{id}/cancel` 或 `/renders/{id}/resume` | 取消后续动作或查询等待回执的原任务 |
| POST `/branches/{bid}/select` | 传入当前 revision、候选 order_id 和独立 request_id，核对归属、输入和文件后追加修订 |

网络超时时用相同请求 ID 和相同参数重试。额度不足返回 402，资源不可见返回 404，修订或报价冲突返回 409，参数非法返回 422。确认会锁定项目和工作区额度，在同一事务写入订单与预扣。动作键随订单保存，提交前和收到任务号后分别落库。

排队取消释放全部预扣。执行中取消会停止后续购买，已提交动作继续对账。重启时释放未执行的排队订单，有任务号则先查询；提交状态不明且无任务号时保留待核实金额，禁止自动重发。回执超价时停止，用户结算受逐项和总额双重限制。下载失败仍保留已核实的回执、已有文件及释放金额。待核实订单需要人工对账。模拟账单不参与真实价格校准。

## 验证与回退

```sh
python -m pytest -q -rs tests/test_scene_budget.py tests/test_scene_render.py tests/test_scene_composition.py tests/test_scene_migration.py
cd sl-vue
npm run test
npm run type-check
npm run build
```

停用时先清空 `SCENE_RENDER_WORKSPACES` 并重启，核对运行中和待核实订单。按需关闭编排入口。保留订单数据库和输出目录以便追溯。降至 `025` 会删除场景订单表，先备份并在隔离副本验证，勿用降级清理额度。
