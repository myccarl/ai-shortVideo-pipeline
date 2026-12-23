# 阶段 6 发布实验：验收与运行

范围是 Web 工作台内的离线制作、人工登记、指标导入与可撤回的建议。
这里的「发布」不是代发：没有平台发帖、外部消息或付费模型任务。模拟数据不代表真实投放效果。

## 开关与升级

先备份数据库、输出目录及账单，在隔离副本验证，再停旧写入进程执行
`python -m alembic upgrade head`，用 `python -m alembic current` 核对唯一 head 为 035。
不能用 create_all 或 stamp 代替已有库迁移。

| 版本 | 范围 |
| --- | --- |
| 029 | R 对照和 A/B/C 变体，冻结来源与差异 |
| 030–032 | 批次、动作和账单，项目编号扩宽，工作区额度版本 |
| 033 | 人工登记和命令审计 |
| 034 | 独立累计快照；旧视频 workspace_id 初始为空，不猜测归属 |
| 035 | 证据报告、审批范围、过期和失效标记 |

三个 EXPERIMENT 开关都是逗号分隔的工作区 ID 白名单，默认空。
只在隔离的演练环境设置以下示例，禁止在生产开启模拟管线：

```dotenv
WEB_FAKE_PIPELINE=1
SCENE_GRAPH_WORKSPACES=default
SCENE_STUDIO_WORKSPACES=default
SCENE_RENDER_WORKSPACES=default
EXPERIMENT_WORKSPACES=default
EXPERIMENT_IMPORT_WORKSPACES=default
EXPERIMENT_INSIGHT_WORKSPACES=default
```

除演示外，旧视频先用本机受信任的维护账号执行
`python -m scripts.confirm_video_ownership WORKSPACE VIDEO1 VIDEO2`。
只列显式指定且有唯一项目归属的未分配候选；一批最多 100 条。
人工核对后用相同命令加 `--operator 操作人 --confirm 预览摘要`。
项目变化、无归属、跨工作区或重复分配均整批拒绝，成功后保留项目审计。
无证据的历史记录继续隔离，不按标题或默认工作区补写。

## 工作台流程与接口

在项目画布的发布实验里选「已创建」。E 表示
`/api/v1/web/projects/{project_id}/experiments/{experiment_id}`，请求沿用 Web 身份。

1. 先确认 R 成片，预览三种单因素差异。创建实验只生成独立分支，不采购。
   核对批次报价、预算上限后确认。部分失败先查 `GET E/batches`，用原批次续办。
   已消费的镜头不得再次购买；账单存疑保留待核实额度，不要手工清空。
2. 「交付与复盘」核对成片。`GET E/variants/{id}/delivery` 返回清单；
   `?download=true` 返回校验过的字节。并排比较不代表发布。
   人工核对版权与平台声明后 `POST E/publications`。未知作品 ID 暂存，重发新建记录。
   `POST E/publications/withdraw` 可撤回或记删帖。所有更正保留版本和原因。
   模拟登记要求模拟实验和隔离演示环境同时成立；关闭模拟环境后仍可查档、撤回。
   补录作品时复核原交付的成片和音乐；已有观测的主发布不得换作品或改观察窗口。
   登记有误时可撤回，或更正为不参评的补充发布。
3. 选平台、账号和带偏移的截止时点。CSV/XLSX 最多 4 MB、5000 行、64 列，作品 ID 用文本。
   `POST E/imports/preview` 不入账；映射变更须重新预览。`POST E/imports/confirm`
   绑定文件、账号、映射、观察时点、发布版本与冲突证据。累计快照不相加。
   同窗更正逐行勾选并填原因；`POST E/imports/undo` 撤销整批，保留原始快照。
4. `GET E/report` 只读。比较同平台同账号、同流量条件与互动口径、发布相差至多 24 小时、
   72–74 小时首份完整快照、每版至少 1000 播放。三版齐备且领先至少 3 个百分点，
   不低于 R、互动率相对 R 不下降超过 1 个百分点。无合格 R 最多显示组内领先。
   缺回执显示已知小计；多因素不归为单节点建议。观察结果不证明因果。
5. 创建者用 `POST E/reports/freeze` 冻结证据；本人用
   `POST E/insights/{id}/approve` 或 `/revoke` 审批。按工作区、本人、品类、风格、平台、
   账号过滤。`GET /api/v1/web/experiment-preferences` 默认只取真实建议。
   新建项目时另选「相关选题」或「创意提示」；模拟仅预览。更正、撤销或到期后不再引用。

## 可复现的离线验收

在空的本地 PostgreSQL 测试库，使用独立 OUTPUT_DIR、REVIEW_ISOLATED=1 和上述离线环境。
CI 的回退测试会移除新表，只允许在可丢弃的数据库运行。禁止指向生产库。

```bash
python -m alembic upgrade head
python -m alembic downgrade 031
python -m alembic upgrade head
python -m pytest -m pg -q
PHASE6_EVIDENCE_DIR=/tmp/phase6-new python -m pytest -q tests/test_experiment_e2e.py::test_offline_acceptance_with_partial_resume
```

证据目录须不存在。测试自动准备独立夹具，输出 R/A/B/C.mp4、sample.csv 与 evidence.json。
四份 MP4 是合成测试素材，验证字节、时长和任务复用，不用于评价真实画质。
离线样例：蓝杯 B 在合成前中断，续办沿用同一视频任务；模拟结算 3.43 元，
真实样本 0、外部调用费用 0 元。R/A/B/C 完播率为 32%/35%/41%/33%，
B 比 A 高 6 个百分点、比 R 高 9 个百分点；C 播放最多（12000）。
证据中有异常行、映射、分支修订、逐动作金额和同一证据的批准与撤回。

常规回归在另一个不带测试库变量的进程运行 `python -m pytest -v --durations=30`。
前端在 sl-vue 执行 `npm ci`、`npm run type-check`、`npm test`、`npm run build`
和 `VITE_DEMO=1 npm run build -- --outDir dist/demo`。静态演示只读，不能代替连接离线后端的人工验收。

## 回退

先移出经验和导入白名单，再关闭该工作区的 SCENE_RENDER_WORKSPACES（保留读取和对账）。
核对所有在途订单及保留额度；保留资产和审计。不要在有真实记录的库上 downgrade 删除历史。
需要回滚应用时先确认与 035 兼容并演练备份恢复。真实试点、付费额度和上线另行授权。
