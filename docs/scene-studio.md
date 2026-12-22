# 创作模式、手动连线与分支

## 本地试用

先备份，再为测试服务指定独立的 PostgreSQL 和输出目录。执行 `python -m alembic upgrade head`，确认包含迁移 `027`。在 FastAPI 进程设置以下变量并重启，工作区 ID 按实际情况替换。两份名单都包含该工作区才开放创作模式，默认关闭。

```sh
export SCENE_GRAPH_WORKSPACES=default
export SCENE_STUDIO_WORKSPACES=default
```

只编辑和选用已有版本无需配置生成。若要跑[离线生成和合成](scene-render.md)，再设置 `WEB_FAKE_PIPELINE=1` 和 `SCENE_RENDER_WORKSPACES=default`。模拟订单会占用测试库额度。使用 `VITE_DEMO=1` 构建的前端仅从演示快照展示镜头，不调用创作写接口。

## 从原片试做另一版

1. 打开项目画布的「创作模式」。若尚无分支，确认「从当前项目建立基线」。仅打开页面不会建立基线。缺少逐镜快照时，不能把旧成片拆成可编辑镜头。
2. 在场景卡点「+」，从指定修订新建分支。两条分支引用相同的原始素材，之后独立记录编排与选用版本。新建后续镜头会插入一场 3–15 秒的草稿，默认不入片。添加渲染方案只记录意向，生成需另行报价确认。
3. 从来源端口拖到目标，或依次点选来源和目标。商品可引用到镜头，独立首帧只适用于所属镜头。上一镜尾帧可接下一镜，场尾可接下一场首镜。整场只允许从首镜输入、从场尾输出。将场景输出接入成片可让该场参与合成，成片至少保留一场。
4. 检查将被替换的输入和受影响的镜头、场景及成片，再点「确认变更」。取消不写修订。切回独立首帧便会解除上游尾帧依赖。移动场景卡只调整本机布局，按项目和分支保存。用 Tab 访问按钮，上下方向键定位场景，Enter 打开卡片，Esc 取消选择或退出面板。
5. 在镜头详情中切换已有版本，或从本项目另一个未归档分支冻结同一镜头的指定版本。冻结要求首帧或尾帧绑定一致，保留来源修订、版本和文件哈希。源分支后续改选不跟随。整场视频不拆成独立镜头版本。
6. 在分支面板切换、重命名、归档或恢复。切换只影响当前标签页。基线与当前方案不能归档。排队、执行和待核实期间锁定破坏性操作。撤销写入新修订，已有账单保持不变。这里只能[合并相邻场景](scene-graph.md)，没有分支合并和物理删除。
7. 点「设为当前方案」或「采用此修订」更新默认分支。工作台单独展示明确采用的修订，有效成片可只读播放，整场素材标明来源。若采用时没有有效成片，或播放时素材已不可用，不提供该播放链接。后续编辑不会自动替换已采用的成片，普通模式原片保留。

## 接口与冲突处理

接口前缀为 `/api/v1/web/projects/{project_id}`，下表中的 `B` 表示 `/branches/{branch_id}`。写操作使用唯一 `request_id`。分支编辑须携带读取时的 `revision`。

| 请求 | 用法 |
| --- | --- |
| GET `/studio`、GET `B/studio` | 分支列表和最近 50 条操作记录、指定分支的图与可用选项 |
| POST `/branches` | 首次建基线，或指定 `parent_id`、`revision` 和 `name` 派生 |
| POST `B/lifecycle` | 带 `meta_version` 和 `action`，支持 switch、rename、archive、restore、choose。仅 rename 附加 name |
| POST `B/studio/preview` | 返回原关系、影响范围和 `preview_hash`，不改图、不扣款 |
| POST `B/studio` | 原预览请求附加 `preview_hash`。服务端重新校验修订、资源及关系 |
| POST `B/commands` | 沿用镜头编辑、场景编排和撤销。开启创作模式后，换首帧、接续和镜头选版须走预览确认 |

预览与提交共用以下参数。端口使用稳定 ID，显示序号不能替代资源或镜头 ID。

| action | target | 其余字段 |
| --- | --- | --- |
| connect、disconnect | 目标镜头 ID | port 取 product、frame、tail 或 scene_tail，source 分别为商品、首帧、上一镜或上一场 ID |
| connect、disconnect | `final` | port 为 output，source 为场景 ID |
| append | 前一场 ID | visual、seconds |
| variant | 场景 ID | mode 为 per_shot 或 whole_scene |
| version | 镜头 ID | version |
| freeze | 镜头 ID | source 为来源分支 ID，另传 source_revision、version |

遇到 409 时刷新分支并重新预览，核对其他标签页的改动。422 表示连接或参数无效，404 可能表示资源不在当前工作区。断线重连时读取分支快照，迟到任务仍归原分支。

## 停用与回退

先关闭场景生成入口，核对在途订单，再从创作名单移除工作区并重启。保留库表与素材即可再次启用。若必须回退代码，在隔离副本先验证备份恢复。`alembic downgrade 026` 会删除分支状态列与审计表，无法将新修订转换为旧格式。需要恢复旧语义时使用迁移前备份，并单独核对之后的订单。
