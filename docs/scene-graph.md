# 场景编排与过期传播

## 使用方式

先在隔离库执行 `python -m alembic upgrade head`，确认数据库版本与当前代码一致（编排表始于 `025`，分支状态列始于 `027`）。仅对测试工作区设置 `SCENE_GRAPH_WORKSPACES=default`，多个工作区 ID 用逗号分隔，重启 FastAPI。默认空名单，不显示入口，场景接口返回 404。该开关不启用原生整场生成。

1. 打开有逐镜快照的项目画布，点击「场景编排」。第一次只读检查当前项目。旧成片没有镜头快照时，保留原项目预览，不猜测镜头边界。
2. 点击「从当前项目建立基线」。按会话中的原顺序为每镜建立稳定 ID 和独立场景。原始 `clip_no`、下标及版本映射保留。重复请求复用首个基线，日常项目之后的编辑不会重置它。已归档媒体须在本项目资源表中登记。
3. 逐场查看提示，按需要合并下一场。地点、场景编号、主体或商品冲突及线索缺失需明确确认。文字相似度只作提示。已经合并的场景可在第二镜或后续镜头处分开。编辑名称后离开输入框即保存，使用「上移」重排。
4. 撤销会建立新修订，连续撤销可逐步回到起点。重排不会自动把接续源改成新邻居。刷新画布后再次打开面板，读取上次保存的编排。若收到版本冲突提示，关闭面板重新打开，核对当前修订后再操作。

场景编排面板只操作基线。派生分支、选版和手动连线请打开[创作模式](scene-studio.md)。需要验证生成与结算时，在隔离环境另行启用[场景模拟](scene-render.md)。

## 数据与一致性

- `scene_branches` 记录所属工作区、项目、父分支和起点修订。基线创建键按工作区和项目唯一。项目行锁串行化建基线、派生和修改。父分支的修订不会被子分支修改。
- `scene_revisions` 按分支和修订号追加快照、操作人、请求摘要、撤销目标和工程图投影。只引用项目已有素材，修订间不复制视频。写入后从数据库回读快照，重新计算投影。读写遇到不一致时返回 409。普通项目继续使用原会话和已有工程图，不把创作分支写回原项目。
- [导入与存储](../services/generation/scene_store.py) 复用原工程图的会话选择和版本投影。服务端按项目资产 ID 匹配文件并计算 SHA-256，用本地 FFmpeg 抽取版本尾帧计算摘要。读取时再次校验文件。已选视频、首帧、商品、成片缺失或内容不符会报告错误，未选文件的问题列在 `unavailable_assets`。不发起补拍或下载。
- [编排与过期计算](../services/generation/scene_graph.py) 区分定义和渲染结果。逐镜结果包含有序资产、版本和时间表。整场结果只引用一个资产，保留内部逻辑窗口、来源修订、参数和出口尾帧。窗口默认未验证。拆分或合并会在新修订使用保留的逐镜版本，整场资产仍由历史修订引用。没有独立镜头文件时不可凭逻辑窗口推断可用素材。
- `direct` 用原工程图的版本比较规则检测现存输入差异。`planned` 按有向无环图拓扑顺序向后传播。整场内部改画面只列一个场景，接续该出口的后继才受影响。手选首帧会替换尾帧输入。只改旁白影响配音、字幕和关联成片。改回相同输入后重新比对，不累积脏标记。
- `charged_cny` 始终为 0。没有需更新项且无错误时 `estimate_cny` 为 0，其他情况返回空值。真实分项报价及下单属于 5c。原有的逐镜估价、预算及抽检机制未接入场景命令。

## 接口速查

统一前缀为 `/api/v1/web/projects/{project_id}`。工作区来自登录上下文，不能提交工作区、服务器路径或外部文件。下列写操作都要求 `request_id`。同一分支相同命令 ID 与相同参数返回原修订，参数冲突返回 409，非法操作返回 422。

| 方法 | 路径 | 用法 |
| --- | --- | --- |
| GET | `/branches` | 查看是否有镜头快照和已有分支，不建基线 |
| POST | `/branches` | 仅传请求 ID 建基线。派生时另传 `parent_id`、`revision`、`name` |
| GET | `/branches/{id}/graph` | 默认读取分支头，查询参数 `revision` 可指定历史修订 |
| POST | `/branches/{id}/commands` | 提交预期 `revision`、`action`、请求 ID 和该操作参数 |

| action | 参数 |
| --- | --- |
| `rename` | `scene_id`、`name` |
| `merge` | `scene_id` 与下一场 `source_id`，存在冲突时须显式 `confirm=true` |
| `split` | `scene_id` 与新场首镜 `shot_id` |
| `reorder` | `order` 为所有场景 ID 的完整排列 |
| `edit` | `shot_id`、`visual` 或 `narration` |
| `select` | `shot_id` 与该镜头已有的 `version` |
| `link` | 目标 `scene_id` 与相邻前场 `source_id` |
| `frame` | `shot_id` 与该镜已有候选的 `frame_id` |
| `undo` | 无其他参数 |

## 验证与回退

```sh
python -m pytest -q -rs tests/test_scene_graph.py tests/test_scene_migration.py tests/test_graph_tables.py tests/test_stale_engine.py tests/test_script_redo.py tests/test_script_redo_regressions.py tests/test_product_subjects.py
cd sl-vue
npm run test
npm run type-check
npm run build
```

迁移用例在 `DATABASE_URL` 指向的 PostgreSQL 中创建临时 schema 并回滚。验收使用隔离库。日常停用时清空工作区名单并重启，保留分支和修订。数据库降至 `024` 会删除这两张表，须先备份并在副本演练。
