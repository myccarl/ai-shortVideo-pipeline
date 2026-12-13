# 第 2 轮交付报告：换引擎（模型能力层 + 新一代模型 + 角色资产 + 选优）

- 分支：`feat/round2-engine`（基于 `feat/round1-quality-baseline` `7b82753`）
- 完成日期：2026-12-10
- 执行人：Claude Code。本轮直接由 Claude 实现，没有交给 Antigravity
- **本轮没有修改默认视频模型**：默认仍是 `kling`（可灵 2.5 Turbo 旧版接口）。换不换，等看完 A/B 对比再定
- **开发和测试期间没有调用任何付费接口**：所有验证都在假管线或 mock 上完成

---

## 一、模型核实表（第 1 步，2026-12-10）

各模型的官方文档都通过浏览器直接阅读。抓取工具被可灵和 Atlas 的站点拦截，所以没有用它。

| 模型 | 端点 | 鉴权 | 时长 | 参考图 | 原生音频 | 多镜头 | 单价（720p） | 结论 |
|---|---|---|---|---|---|---|---|---|
| 可灵 2.5 Turbo（现有） | `POST /v1/videos/image2video` | AK/SK 生成的 JWT（旧版接口） | 5 / 10 | 只有首帧 | 无 | 无 | $0.042/s | 现有生产路径，不变 |
| **可灵 3.0** | `POST /image-to-video/kling-3.0` | `Authorization: Bearer <API Key>` | 3–15 整数 | 首帧 + 尾帧；最多 3 个 Element（需先建主体） | `settings.audio = native \| off` | `multi_shot`，最多 6 个镜头 | 无音频 $0.084/s，有音频 $0.126/s | **已接入**（多镜头和 Element 本轮未启用） |
| **可灵 4.0 Flash** | `POST /omni-video/kling-4.0-flash` | 同上 | 3–20 整数 | `first_frame` + `refer_image`，图片合计 ≤ 10 张 | 总是生成（`native \| original`，没有关闭选项） | — | $0.094/s（只有 720p） | **已接入**，多参考图不用先建主体 |
| Seedance 2.0 Fast（Atlas Cloud） | `POST https://api.atlascloud.ai/api/v1/model/generateVideo`，轮询 `GET /model/prediction/{id}` | Bearer | 4–15（或 -1 由模型自定） | 图生视频只支持 `image` 和 `last_image`；多参考图要走 reference-to-video，最多 9 张，但不能指定首帧 | `generate_audio`（默认 true） | — | **页面数字互相矛盾**（$0.022 到 $0.1/s），标为未核实，默认按 $0.081/s 估算 | 现有实现与官方 schema 一致 |
| MuAPI / UberLLM（Seedance 中转） | — | — | — | — | — | — | 未核实 | 保留原实现，在界面上标「接口未核实」 |
| Gemini Omni 1.2 Flash | Interactions API + Files API（需要 `google-genai >= 2.30.1`） | `GEMINI_API_KEY` | 3–15 | 最多 6 张参考图 | 有 | — | 约 $0.07/s；没有免费额度 | **本轮不接入**，原因见下 |

**核实来源：**
- 可灵图生视频（3.0）：<https://kling.ai/document-api/api/video/3-0-omni/image-to-video>
- 可灵 4.0 Flash Omni：<https://kling.ai/document-api/api/video/4-0-flash/video-omni>
- 可灵鉴权（新版只认 API Key，域名为 `api-singapore.klingai.com`）：<https://kling.ai/document-api/api/get-started/authentication>
- 可灵定价：<https://kling.ai/document-api/pricing/base/video>
- Atlas Seedance 2.0 i2v：<https://www.atlascloud.ai/docs/more-models/bytedance/seedance-2.0-image-to-video/generateVideo>
- Atlas reference-to-video：<https://www.atlascloud.ai/docs/more-models/bytedance/seedance-2.0-reference-to-video/generateVideo>
- Gemini Omni Flash：<https://aistudio.google.com/docs/models/gemini-omni-flash>
- Gemini 可用地区：<https://aistudio.google.com/docs/available-regions>

**Gemini Omni 为什么不接：**
1. 官方可用地区列表里没有中国大陆和香港。
2. 调用方式是 Interactions API 加 Files API 上传，需要新增 `google-genai` 依赖。
3. 参数细节页（`omni.md`）本轮没有完整核实。

按「未核实就不默认开启」的规则，本轮只记录结论。如果以后在境外服务器上部署，可以把它加成实验性 provider。

**发现的问题：** 旧的 `providers/kling3.py` 是第 5 月写的 PoC，端点 `/v1/videos/text2video_v3`、参数 `enable_native_audio`、`narration` 全是假设的，和官方文档都对不上。本轮已整个替换，相关的旧测试和旧对比脚本 `run_kling3_ab_compare.py` 一并删除。

**要注意的一点：** 可灵新版接口（3.0 / 4.0）**只认 API Key**，旧的 AK/SK 只对旧版接口有效。要用新模型，需要在可灵控制台新建 API Key，填进 `KLING_API_KEY`。官方文档只给出了境外域名 `api-singapore.klingai.com`，**国内域名没有在文档里核实**。

## 二、各 provider 的能力声明表

这些能力写在 `layers/L3_visual/providers/registry.py` 里。

| name | 时长 | 额外参考图 | 原生音频 | 接口核实 | 单价核实 | 估算单价 |
|---|---|---|---|---|---|---|
| `kling`（默认） | 5, 10 | 0 | none | ✅ | ✅ | ≈ ¥0.30/s |
| `kling3` | 3–15 | 0（Element 未接入） | optional | ✅ | ✅ | ≈ ¥0.60/s（开音频 ≈ ¥0.91/s） |
| `kling4_flash` | 3–20 | 9 | always | ✅ | ✅ | ≈ ¥0.68/s |
| `atlascloud` | 4–15 | 0 | optional | ✅ | ❌ | ≈ ¥0.58/s |
| `muapi` | 4–15 | 0 | optional | ❌ | ❌ | ¥0.60/s |
| `uberllm` | 5, 10 | 0 | optional | ❌ | ❌ | ¥0.60/s |

美元按 `USD_CNY_RATE=7.2` 换算，所有单价都可以在 `.env` 里覆盖。

## 三、每一步的改动

| # | 内容 | 主要文件 |
|---|---|---|
| 1 | 官方文档核实（见第一节） | — |
| 2 | **模型能力层**：注册表、按能力修正时长（`DURATION_ADJUSTED`）、按上限截断参考图、`VIDEO_PROVIDER_FALLBACK` 回退链（`PROVIDER_FALLBACK`）、结果上记录实际使用的模型、费用、音频和参考图张数；`image_to_video` 的 if 分支链改为查注册表 | `providers/registry.py`、`providers/base.py`、`image_to_video.py` |
| 3 | **新模型**：可灵 3.0 和 4.0 Flash 按官方 schema 重写（Bearer 鉴权、`contents/settings` 请求体、`/tasks` 轮询）；Seedance 补上能力声明 | `providers/kling3.py` |
| 4 | **角色资产库**：迁移 015 新增 `character_assets` 表，`web_projects` 加 `video_provider` 列；首次使用时导入 yaml 参考图；按「正面 → 3/4 侧 → 侧面 → 半身 …」挑图，同一视角优先不重复；数据库不可用时退回 yaml；预留了主体 ID 缓存字段；Web 新增「角色」页（上传、启停、多视角生成先报价再确认、采纳） | `db/migrations/versions/015_*.py`、`services/characters/assets.py`、`api/web_api.py`、`CharactersView.vue` |
| 5 | **多候选选优**：`FIRST_FRAME_CANDIDATES>1` 时首帧出 N 张，去掉有伪影的，用 `pick_best_candidate` 的同一套打分（提示词相关度 + 人脸相似度）选最好的，落选图保留；`VIDEO_CANDIDATES>1` 时同一首帧出 N 条视频，按中间帧打分取最优，**每条的费用都计入**；分数写进质量报告 | `image_to_video.py`、`orchestrator.py` |
| 6 | **放开时长**：时长规划按模型能力选「能装下旁白 + 0.4s 余量」的最短一档；分镜编辑的时长校验按能力；字数上限 5s / 10s 仍是 40 / 82 字，其余时长按每秒 8.2 字线性计算，前后端同一套规则 | `visual_planner.py`、`schemas.py`、`StoryboardEditor.vue` |
| 7 | **成本预估和预算**：统一估算（模型单价 × 时长 × 候选数 + 文生图 + TTS + 质检）；`PROJECT_BUDGET_CNY` 在生成前预估超出时，Web 返回 400 / 飞书提示并停止；生成中累计费用将超出时暂停在当前段；Web 新增 `/estimate` 接口，分镜页显示预估总费用和预算 | `services/generation/cost.py`、`orchestrator.py`、`web_api.py` |
| 8 | **保留原生环境声**：`KEEP_NATIVE_AMBIENCE=true` 时，把视频自带音轨以 `NATIVE_AMBIENCE_VOLUME` 的音量混在旁白下面，并同样被人声压低（ducking）；默认仍然丢弃 | `mixer.py`、`orchestrator.py` |
| 9 | **A/B 对比工具**：`scripts/ab_providers.py`，同一套分镜、首帧、参考图、配音和后期，只换模型；`--max-cost` 必填，超出拒绝运行；对比时禁用回退；输出各家成片、`ab_report.md/json`，以及可盲评的 `ab_compare.html` | `scripts/ab_providers.py`、`scripts/ab_storyboards/sample_3clips.json` |
| 10 | **假管线**：所有 provider 保留真实能力，只把视频生成换成 ffmpeg 合成；画面上标出模型、时长、参考图张数、候选序号；带原生音频的模型用粉红噪声模拟环境声；文生图也换成本地假实现 | `services/generation/fakes.py` |

另外，顺手修掉了第 1 轮遗留的两个问题：
- 质量报告里的 `caption_source`、`video_duration_after_transitions_sec` 指标名已改成中文。
- 新增了真实测量环境声压低效果的测试（ducking 实测）。

## 四、和任务书不一致的地方

1. **执行人**：任务书原定交给 Antigravity，用户改为让 Claude 直接做。
2. **`FIRST_FRAME_CANDIDATES` 默认值是 1，不是任务书写的 2**。原因：
   - 默认值为 2 会让每段多一次文生图费用，还会多出 GLM 打分调用。
   - 这和「默认行为不变」这条约束冲突。

   功能已经接通，建议看完 A/B 结果后再决定是否改成 2。
3. **飞书确认方案的消息里没有加预估费用这一行**。原因：
   - 这样黄金测试可以完全不动。
   - 预估费用在 Web 分镜页和 `/estimate` 接口里都能看到。
   - 预算拦截在飞书端同样生效：超预算时会单独发一条提示。
4. **没有单独新增 `fake_basic` / `fake_pro` 这类假 provider**。改为在假模式下让**所有真实 provider 保留真实能力**，只把视频生成换成假的。这样测到的时长修正、参考图截断、回退、成本，和生产环境完全一致，比另造几个假的更可靠。
5. **可灵 3.0 的多镜头和 Element 没有启用**：
   - 多镜头要把我们的分镜结构改成「一次请求出多段」，属于第 3 轮的范围。
   - Element 要先调用主体管理接口建主体，本轮先用不需要建主体的 4.0 Flash 来提供多参考图。数据表里已经预留了主体 ID 缓存字段。
6. **可灵 2.5 Turbo 的估算单价改了**：从旧的 ¥0.10/s 改为官方价 $0.042/s（约 ¥0.30/s），用于 A/B、Web 预估和预算累计。飞书片段消息里的费用数字仍是旧算法，所以黄金测试不变；两边的数字会不一样，这是已知的。

## 五、验证

- **后端全量**：877 passed / 13 failed / 1 skipped。13 个失败全部是原有的历史失败，和基线完全相同。
- **PostgreSQL 16**：`-m pg` 测试通过；迁移 015 做过 upgrade → downgrade → upgrade 往返，表结构和索引都已确认。
- **黄金测试 `test_generation_golden.py`：没有改动，全部通过**。默认路径的调用参数一个都没多：只有选了非默认模型或有参考图时，才会传 `provider` / `ref_image_paths`。
- **前端**：`type-check` 0 错误，30 个单测通过（新增模型选择用例），`build` 通过。
- **新增测试**：
  - `test_video_registry_round2.py`（11 个）：时长修正、费用、参考图截断、回退、全部失败，以及按官方 schema 断言请求体、Bearer 鉴权、`/tasks` 轮询、任务失败、缺少 Key。
  - `test_round2_engine.py`（11 个）：时长规划、字数上限、费用和预算、参考图排序、**原生环境声实测**（有人声时环境声比空档低 ≥ 6 dB）、4.0 Flash 项目全流程、预算拦截、默认项目仍是 5/10 秒、角色库上传/启停/防路径穿越、三视图生成和采纳、首帧和视频候选选优。
  - `test_ab_providers.py`（2 个）：超预算拒绝运行；假模式产出成片、报告和盲评页。
- **浏览器实测（假管线，`FIRST_FRAME_CANDIDATES=2`、`KEEP_NATIVE_AMBIENCE=true`）**，选可灵 4.0 Flash + 角色苏晚，逐项检查：
  - 新建项目：下拉框里有 6 个模型，单价和能力标签都显示。
  - 分镜编辑：时长下拉为 3–20 秒；把第 1 段改成 6 秒并保存后，字数上限变成 49 字，预估总费用从 ¥8.00 变成 ¥9.35。
  - 逐段生成 3 段后出片，响度 -13.9 LUFS。
  - 逐段明细表：模型都是 kling4_flash；时长 6/3/3 秒；参考图都是 2 张；首帧候选「2 选 1」（第 3 段沿用尾帧，所以没有候选）；三段都有原生音频；费用逐段列出。
  - 抽帧检查：首帧来源依次是 FRESH → FRESH → CHAIN，画面上标出了模型。
  - 角色页：苏晚的正面和侧面图已从 yaml 导入；点「先看报价」显示「将生成 3 张，预计 ¥0.60」。

## 六、遗留问题

1. **真实画质还没验证**：这是本轮最大的未知。需要用户配好密钥（`KLING_API_KEY`、`ATLASCLOUD_API_KEY`）后跑 A/B，见第八节。
2. **国内能否调用可灵新版接口**：官方文档只给出了新加坡域名，国内服务器能不能用、延迟多少，要实测才知道。
3. **Seedance 单价没有核实**：Atlas 页面上的数字互相矛盾，跑一次之后按账单校准 `ATLASCLOUD_USD_PER_SEC`。
4. **多参考图只对 4.0 Flash 生效**：
   - 可灵 3.0 要走 Element。
   - Seedance 要走 reference-to-video，这条路不能指定首帧，和我们「首帧 + 运镜」的结构冲突，需要单独设计。
5. **首帧和视频候选的打分用的是 GLM-4V**（`validators.composite_score`）：每张候选会多一次 GLM 调用，这部分费用**没有计入预估**，开候选前要心里有数。
6. **生成中超预算暂停后**，回复「1.继续」会接着生成。前提是先调高预算，否则会再次被拦下。这个流程目前只做了单测，没有做端到端测试。
7. **原有 13 个失败测试仍未处理**，留到工程化那一轮。

## 七、假管线 A/B 报告示例

运行命令：

```bash
python scripts/ab_providers.py --fake --storyboard scripts/ab_storyboards/sample_3clips.json \
  --providers kling,kling3,kling4_flash,atlascloud --max-cost 50
```

生成的 `ab_report.md` 如下：

```markdown
# 视频模型 A/B 对比：深夜加班后的三个坏习惯

> ⚠️ 假管线模式：视频是 ffmpeg 合成的占位画面，费用是按单价估算的，**不代表真实画质**。

- 预估总费用：¥39.74（共享首帧 ¥0.6，共享配音 ¥0.031）
- 单价未核实：atlascloud（以账单为准）

| 模型 | 成片 | 费用 | 耗时 | 失败段 | 视觉评审 | 告警 |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| 可灵 2.5 Turbo（旧版接口） (`kling`) | kling.mp4 | ¥4.79 | 1.1s | 0 | 86 | DURATION_ADJUSTED；DURATION_ADJUSTED |
| 可灵 3.0 (`kling3`) | kling3.mp4 | ¥11.14 | 1.3s | 0 | 86 | — |
| 可灵 4.0 Flash（Omni） (`kling4_flash`) | kling4_flash.mp4 | ¥12.43 | 1.4s | 0 | 86 | — |
| Seedance 2.0 Fast（Atlas Cloud） (`atlascloud`) | atlascloud.mp4 | ¥10.75 | 1.3s | 0 | 86 | — |
```

`kling` 那一行的 `DURATION_ADJUSTED`，是示例分镜里的 7 秒和 6 秒镜头被修正成了 5 秒：旧模型只支持 5 秒和 10 秒。

## 八、给用户的 A/B 实测建议

- **参加对比的模型**：`kling`（现状基线）、`kling4_flash`（多参考图 + 原生音频）、`atlascloud`（Seedance 2.0 Fast）。如果预算够，可以再加 `kling3`。
- **分镜**：先用仓库自带的 `sample_3clips.json`（3 段、共 18 秒、带角色苏晚），再换成你常做题材的 1–2 条真实分镜。
- **费用预估**：
  - 3 家各跑 1 次自带分镜，约 ¥28。
  - 4 家约 ¥40。
  - `--repeat 2` 看稳定性，费用翻倍。
  - 建议首次运行用 `--max-cost 30`，只跑 3 家。
- **看什么**：
  1. 打开 `ab_compare.html`，先盲评打分，再揭晓模型名。
  2. 重点看三段之间人物是否一致，这是多参考图的价值所在。
  3. 看运镜是否自然、有没有文字伪影。
  4. 结合 `ab_report.md` 里的费用和耗时一起判断。
