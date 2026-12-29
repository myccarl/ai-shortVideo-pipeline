# 阶段 7 工程验收索引

下表标注每组场景的验证边界和复查入口。Python 文件位于 tests/，前端用例位于 sl-vue/src/__tests__/。自动化仅使用隔离数据和模拟服务。真实手机、外网 HTTPS、商家签收、投放、付款和多店长期复购需独立验证。具体操作见[交付指南](merchant-delivery.md)。

| 编号 | 覆盖范围 | 证据或待查项 |
|---|---|---|
| A01 | 同名、同图、切换用户 | test_merchant.py、商家空间前端测试 |
| A02 | 用途分离、部分撤回 | test_merchant_selection.py、test_client_review.py |
| A03 | 工单并发、丢回执、异参拒绝 | test_merchant_pg.py、test_merchant_replay.py |
| A04 | 缺项留稿和交接 | test_merchant.py 的 draft_handoff |
| B01 | 三种引导模式和无价稿 | test_merchant_briefs.py 的 b01 |
| B02 | 图片顺序、价格、事实、授权变更 | 同文件 b02、test_merchant_brief_pg.py |
| B03 | 实拍裁剪、环境音、定格 | 同文件 b03、test_merchant_footage.py |
| B04 | 三镜、价格卡、品牌尾、取消确认 | 同文件 b04 |
| C01 | Web 作业预检及冻结 | test_merchant_canvas.py 的 c01_c03_c06、test_canvas_source.py |
| C02 | 同稿并发与回放 | test_merchant_canvas_pg.py |
| C03 | 换卡、换源及执行中作业 | test_canvas_source.py、test_merchant_canvas_dependencies.py |
| C04 | 手工 MP4、缺轨、无归属来源 | test_merchant_canvas.py 的 c02_c04、test_canvas_source.py |
| C05 | 文件暂存、空间不足、提交中断 | test_merchant_canvas.py 的 c05、test_merchant_canvas_pg.py |
| C06 | 刷新、返回、重新打开 | commercial_canvas.spec.ts |
| C07 | 商业项目隔离 | test_merchant_canvas.py、test_canvas*.py。商业入口仅支持独立保存 |
| C08 | 变帧率、交叠、定格、品牌尾 | test_canvas_source.py。无可信映射时按整片审看 |
| C09 | 19.90 改为周末 16.90 | test_merchant_canvas.py 的 c09_c11，逐项对照底片与干声摘要 |
| C10 | 多处旧价与冲突条件 | test_merchant_canvas_prices.py、test_merchant_delivery.py。无文本依据的画面和口播由制作人检查 |
| C11 | 换第二镜并改价，保留其余镜头和干声 | c09_c11，合成色块模拟实拍，解码检查 6.2 秒及前后镜。未用真实门店倒奶素材 |
| C12 | 旁白、字幕、封面及独立品牌层 | test_merchant_canvas_refinement.py、test_merchant_delivery.py、c09_c11。音色与语速需另备已授权录音，定制 Logo 走原品牌任务 |
| C13 | 片段长度、模型能力与原片状态 | test_segments.py。原生成服务模拟，商业画布未开放付费派发 |
| C14 | 首尾帧依赖与回退 | test_take_budget.py、test_experiment_batch_pg.py。模拟链路 |
| C15 | 8.20 原费、1.79 不足、1.80 预留、1.25 结算 | test_take_budget.py 的 c15 和报价变化测试。独立工作区模拟账 |
| C16 | 额度竞争、取消、重复确认 | test_experiment_batch_pg.py、test_take_budget.py。未发真实采购 |
| C17 | 中断、跨月、未决、退款 | test_ecom_resume_accounting.py、test_review6b_round12_ledger.py、test_merchant_delivery.py。分层测试，未接真实供应商 |
| C18 | 缺组件、生成失败和提交中断 | test_ecom_offer_card.py、test_merchant_canvas.py、test_merchant_canvas_pg.py。新文字卡直接本地绘制，未逐一注入全部组合故障 |
| D01 | 隔离邀请与员工会话 | test_client_review.py、client_review.spec.ts |
| D02 | 到期、关停、撤权与媒体 | test_client_review.py 的 permission_changes |
| D03 | 播放与范围请求 | test_client_review.py 的 invite_media_batch |
| D04 | 切点、跨镜和末帧 | test_merchant_canvas_review.py、test_client_review.py |
| D05 | 集中提交、重试与竞争 | test_client_review_pg.py |
| D06 | 请求隔离与迟到结果 | commercial_canvas.spec.ts、client_review.spec.ts |
| D07 | 桌面、小屏及刷新 | Chromium 手机视口 360×800、390×844，桌面 1440×1040。实体机旋转与软键盘待实测 |
| D08 | 代录、转发和指定人 | test_client_review.py、test_merchant_delivery.py，独立核实身份需经办人执行 |
| D09 | 合并、澄清、跨镜定位、轮次 | test_merchant_delivery.py 的 block_unresolved、commercial_canvas.spec.ts。超轮次提示由经办人沟通 |
| D10 | 新旧稿切换与过期确认 | test_client_review.py 的 revision_review、client_review.spec.ts |
| D11 | 多端批准、重试、换版竞争 | test_client_review_pg.py、client_review.spec.ts |
| D12 | 换包、文件变更、撤回、过期 | test_merchant_delivery.py、test_client_review.py |
| E01 | 审看、授权、逐文件与 ZIP | test_merchant_delivery.py，浏览器核对包内四项摘要与清单 |
| E02 | 双封面、文案、话题、声明、平台忙 | test_merchant_delivery.py、三语浏览器演练。平台状态人工录入 |
| E03 | 未知成本、退款、免费和两单贡献 | test_merchant_delivery.py 的 accounts_publication_repeat |
| E04 | 同店新单和跨店隔离 | 同上及 test_merchant.py。只留有效来源引用，重新授权 |
| E05 | 到期副本清理 | test_merchant_delivery.py 的 retire_expired_only。共享内容与重复执行已验证，未在生产执行 |

## 复查方法

在隔离 PostgreSQL 实例上按仓库 CI 初始化数据库，执行下列测试。生产数据和工作区凭据不要用于测试。

```sh
python -m pytest tests/test_merchant*.py tests/test_client_review*.py tests/test_graph_tables.py tests/test_canvas*.py tests/test_caption*.py tests/test_ecom_offer_card.py tests/test_take_budget.py tests/test_segments.py tests/test_scene_budget.py tests/test_ecom_resume_accounting.py tests/test_experiment_batch_pg.py tests/test_review6b_resume_pg.py tests/test_review6b_round12_ledger.py tests/test_review6b_round12_quota.py
cd sl-vue
npm ci
npm test
npm run build
VITE_DEMO=1 npm run build -- --outDir dist/demo
```
