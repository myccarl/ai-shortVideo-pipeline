# 第 1 轮交付报告：质量基线与消除静默降级（Round 1）

- **分支**：`feat/round1-quality-baseline`（基于 `4f1998d` 新建，未合并或推送 `main`）
- **目标**：在不更换核心生成模型的前提下，逐项消除音频、字幕、转场、分镜提示词、角色一致性和自动任务中的静默降级，引入可观测的 `QualityReport`，并升级本地假管线与端到端冒烟脚本，使每项质量改进在本机清晰可见、可听、可测。

---

## 一、提交清单（按执行顺序）

| 序号 | Commit | 说明 |
| --- | --- | --- |
| 1 | `c3b2ecf` | 新增 `QualityReport` 降级告警收集器、DB 元数据持久化、飞书成片摘要尾部提示与 Web 成片页「质量报告」卡片 |
| 2 | `a89309e` | 补齐程序合成 BGM/SFX 素材库与 `manifest.json`、新增 `scripts/add_audio_asset.py`，实现 BGM 淡入淡出、人声 `sidechaincompress` 闪避、两遍 EBU R128 `loudnorm`（-14 LUFS / -1.5 dBTP）及节奏音效前置混音 |
| 3 | `2e8ebd2` | `enable_burn_captions` 默认开启（`True`），建立 TTS 字级时间戳 → Whisper → 字数加权兜底（并 `warn`）优先级，安全区样式 + 无 `libass` 自动 Pillow `overlay` 兜底 |
| 4 | `80cf338` | 新增 `concat_with_transitions`（`xfade` + `acrossfade`）、风格驱动默认 `fade` 0.3s（支持 `cut`）、统一编码参数、转场时长扣减联动 `av_sync`/字幕，失败自动退回 `concat_clips` 并 `warn(TRANSITION_FALLBACK)` |
| 5 | `a7cf963` | 改造 `lobster_visual` 传入完整多段方案（`format_plan_for_visual` + `plan_clips`），按段校验且缺失仅补单段模板并记录降级告警，移除只取第 1 段的旧写法 |
| 6 | `4f6f3c4` | 核实可灵官方 API 并移除无效 `character_ref` 字段；新增 `first_frame_strategy=auto|chain|fresh`（默认 `auto` 换场景重新文生图、同场景沿用尾帧）；抽尾帧失败告警；伪影阻断默认开启且一致性/伪影重试带上限并计入成本 |
| 7 | `4fa5217` | 修复 `run_auto_job`：跳过逐段人工审核跑完多段直至成片（带单段重试上限），并在 `finally` 中无论成功失败均删除 `{cid}#job:{job_id}` 状态行 |
| 8 | `e51d0d8` | 修复 W 轮 3 项前端遗留：新建项目默认风格改回空值、画布审核轨迹标签中文化、窄屏顶部导航及侧栏/审核轨迹可折叠 |
| 9 | `dc7a2f2` | 升级 `services/generation/fakes.py`：合成拟人化逐字语音与精确字级时间戳，串联真实转场、BGM/SFX 闪避混音、两遍 `loudnorm` 与字幕烧录，并在假视频画面渲染镜头号与 `FRESH / CHAIN` 首帧策略标注 |
| 10 | `c56e951` | 新增 `scripts/smoke_real_e2e.py`（`--theme`/`--style`/`--clips`/`--max-cost`/`--fake`），预估成本超限立即拒绝运行，输出 `quality_report.json` 与 `quality_report.md`，并在中英文 README 醒目标注真实 API 费用提示 |
| 11 | `06e5aba` | **独立提交**：更新 `tests/test_generation_golden.py` 期望值（仅 2 处：成片摘要尾部 `TRANSITION_FALLBACK` 告警、跨场景第 2 段 `first_frame_path is None`；写稿/选方案/逐段审核/取消/评分交互文案 0 改动） |
| 12 | `94d5349` | 同步 3 个旧单测期望以匹配第 1 轮默认字幕开启、伪影阻断重试与 `build_ass_content` 样式参数 |

---

## 二、每步改动摘要

1. **降级可见化（`QualityReport`）**
   - 新增 `services/generation/quality.py`（`QualityWarning`、`QualityReport`，提供 `warn`/`metric`/`to_dict`/`from_dict`/`format_summary_line`/`to_markdown`）。
   - `services/generation/persistence.py` 新增 `update_storyboard_metadata`，成片质量报告持久化到 `Storyboard.storyboard_metadata["quality_report"]` 及会话 `last_quality_report`。
   - 成片摘要仅在 `warnings` 非空时追加 `⚠️ 本次成片有 N 项降级：...`；`api/web_api.py` 暴露 `final_video.quality_report`，`sl-vue/src/components/workbench/FinalVideoStage.vue` 渲染「质量报告」卡片。
2. **音频层（BGM / SFX / Ducking / Loudnorm / Rhythm）**
   - `assets/bgm/` 与 `assets/sfx/` 各补齐 5 份程序化合成音频并登记于 `manifest.json`，提供 `scripts/add_audio_asset.py` 辅助增补素材。
   - `layers/L4_audio/bgm.py` 与 `sfx.py` 改为优先读取 `manifest.json` 标签匹配；未精确命中标 `is_fallback=True`（触发 `BGM_FALLBACK`），缺失返回 `None`（触发 `BGM_MISSING` / `SFX_MISSING`）。
   - `layers/L4_audio/mixer.py` 完整实现 BGM 淡入淡出（`afade`）、人声侧链闪避（`sidechaincompress`）、两遍 EBU R128 响度归一化（`-14 LUFS` / `-1.5 dBTP`）及 `measure_loudness()` 实测函数，配置项写入 `config/settings.py` 与 `.env.example`。
   - `layers/L5_postprod/rhythm_editor.py` 新增 `extract_sfx_cues`，在 `orchestrator.finalize` 混音前提取节奏 SFX 标记点并真正混入音轨，删除原先压缩后的空 `apply_rhythm` 调用。
3. **字幕层**
   - `Settings.enable_burn_captions` 默认改为 `True`（同步更新 `.env.example`）。
   - `orchestrator.finalize` 按 **TTS 字级时间戳 → Whisper 对齐 → 按字数加权分配 + `warn(CAPTION_TIMESTAMPS_FALLBACK)`** 的顺序生成字幕，仅使用旁白文本并统一经 `to_simplified_zh` 转简体。
   - `layers/L5_postprod/captions.py` 实现标点优先的 12–15 字断句（`group_words_to_caption_items`）、字数加权兜底（`build_weighted_caption_items`）、风格安全区边距（`MarginV >= 220`），以及在 `ffmpeg` 缺少 `libass`/`drawtext` 时自动启用 Pillow RGBA PNG + `overlay` 烧录路径。
4. **拼接与转场**
   - `layers/L2_creative/style_engine.py` 为 `StyleTemplate` 增加 `transition_type`（默认 `fade`）和 `transition_duration_sec`（默认 `0.3`）。
   - `layers/L3_visual/image_to_video.py` 新增 `concat_with_transitions`（`xfade` + `acrossfade`，统一分辨率/帧率/像素格式，支持 `cut` 硬切）和 `compute_total_duration_after_transitions`。
   - `orchestrator.finalize` 将转场扣减后的真实视频时长传递给 `sfx`/`av_sync`/字幕，失败时退回 `concat_clips` 并 `warn(TRANSITION_FALLBACK)`。
5. **分镜与视觉提示词**
   - `layers/L2_creative/chains.py` 新增 `format_plan_for_visual` 并为 `lobster_visual` 增加 `plan_clips` 入参，输出段数与输入一致。
   - `orchestrator.prepare_storyboard` 传入完整方案片段列表，仅对缺失或为空的单个镜头补齐对应场景模板，并记录 `VISUAL_PROMPT_COUNT_MISMATCH` / `VISUAL_PROMPT_PARTIAL_FALLBACK` 告警。
6. **角色一致性与伪影守卫**
   - 经核实移除可灵 i2v 无效的 `character_ref` 请求体字段（保留函数参数签名以兼容调用方）。
   - `config/settings.py` 与 `.env.example` 新增 `first_frame_strategy`（默认 `auto`）、`text_artifact_guard_blocking`（默认 `True`）、`text_artifact_max_retries`（默认 `2`）、`consistency_max_auto_retries`（默认 `1`）。
   - `layers/L3_visual/image_to_video.py` 实现 `is_same_scene` 与 `decide_first_frame_source`，重试次数封顶并通过 `VideoResult.extra_attempts` 计入成本，重试后仍不达标记录 `CONSISTENCY_LOW` / `TEXT_ARTIFACT` 告警。
7. **自动任务修复与状态清理**
   - `orchestrator.run_auto_job` 跳过逐段人工审核，循环生成并自动锁定全部片段（含单段重试上限 `max_clip_retries=2`），完成后自动进入 `finalize`，且在 `finally` 中调用 `state_store.delete(state_conv_id)` 清理 `{cid}#job:{job_id}`。
   - `services/generation/state.py` 的 `delete` 改用 SQL `DELETE WHERE` 语句，兼容真实异步会话与测试封装会话。
8. **W 轮 3 项前端遗留**
   - `sl-vue/src/views/NewProjectView.vue` 移除挂载时默认选中首个风格的逻辑，使初始值保持为空（沿用后端默认风格）。
   - `sl-vue/src/components/canvas/SessionTimeline.vue` 将全部 `stage` 与 `decision` 英文标签映射为中文。
   - `sl-vue/src/App.vue`、`AppSidebar.vue`、`CanvasView.vue` 适配 `< 1024px` 窄屏：窄屏改为顶部横向导航栏，桌面端侧栏与画布右侧审核轨迹均支持一键收起/展开。
9. **假管线升级**
   - `services/generation/fakes.py` 用 Python + `ffmpeg` 合成逐字拟人语音与静默停顿（使 `sidechaincompress` 闪避听感明显）并返回精确 `WordTimestamp` 列表。
   - 取消对 `concat_with_transitions`、`mixer.mix_simple`、`av_sync`、`extract_last_frame`、`captions` 的 mock，让假管线真实跑完后期链路，并在假视频画面上半安全区用 Pillow 叠加 `CLIP #N` 与 `FRESH / CHAIN` 首帧策略徽标。
10. **真实端到端冒烟脚本与文档**
    - 新增 `scripts/smoke_real_e2e.py`，不经飞书和 Web 直接驱动 `GenerationOrchestrator`，前置及分镜后两次核验预估成本，超过 `--max-cost` 立即退出码 `2` 拒绝执行；完成后在成片同目录写出 `quality_report.json` 与 `quality_report.md`。
    - 更新 `README.md` 与 `README.zh-CN.md`，醒目标注会消耗真实 API 费用。

---

## 三、素材清单与许可证汇总

所有纳入仓库的音频素材均为通过 `ffmpeg` 程序化合成的原创无版权音频（`license: "generated"`），均已在各自 `manifest.json` 登记，可通过 `scripts/add_audio_asset.py` 继续扩充第三方 CC0 / 可商用素材。

### BGM 素材（`assets/bgm/manifest.json`）

| 文件名 | 标签 | BPM | 时长 | 来源 | 许可证 | 兜底默认 |
| --- | --- | --- | --- | --- | --- | --- |
| `chill_warm_pad.mp3` | `chill`, `healing`, `romantic` | 90 | 30.0s | `local:ffmpeg-procedural` | `generated` | 是 |
| `tech_pulse_pad.mp3` | `cyberpunk`, `suspense`, `military` | 118 | 30.0s | `local:ffmpeg-procedural` | `generated` | 否 |
| `epic_rise_pad.mp3` | `epic`, `hot_blooded`, `military` | 128 | 30.0s | `local:ffmpeg-procedural` | `generated` | 否 |
| `upbeat_bright_pad.mp3` | `funny`, `chill`, `chinese` | 112 | 30.0s | `local:ffmpeg-procedural` | `generated` | 否 |
| `soft_melancholy_pad.mp3` | `sad`, `healing`, `romantic` | 78 | 30.0s | `local:ffmpeg-procedural` | `generated` | 否 |

### SFX 素材（`assets/sfx/manifest.json`）

| 文件名 | 标签 | 时长 | 来源 | 许可证 | 说明 |
| --- | --- | --- | --- | --- | --- |
| `whoosh.mp3` | `whoosh`, `wind`, `transition` | 0.6s | `local:ffmpeg-procedural` | `generated` | 转场气流呼啸声 |
| `impact.mp3` | `impact`, `punch`, `explosion`, `thunder` | 0.7s | `local:ffmpeg-procedural` | `generated` | 低频重击冲击音效 |
| `click.mp3` | `click`, `notification`, `office`, `door` | 0.25s | `local:ffmpeg-procedural` | `generated` | 清脆提示点击音 |
| `riser.mp3` | `riser`, `suspense`, `suspense_sting`, `heartbeat` | 1.2s | `local:ffmpeg-procedural` | `generated` | 悬疑升调过渡音效 |
| `chime.mp3` | `chime`, `soft_chime`, `ending_chime`, `success`, `comedy` | 1.0s | `local:ffmpeg-procedural` | `generated` | 清亮收尾提示钟声 |

---

## 四、可灵 `character_ref` 核实结论

- **核实对象**：可灵（Kling AI）图生视频接口 `POST /v1/videos/image2video`
- **官方文档链接**：
  - 图生视频 API 参考：<https://app.klingai.com/cn/dev/document-api/apiReference/model/imageToVideo>
  - 自定义主体/元素（Custom Elements）API：<https://app.klingai.com/cn/dev/document-api/apiReference/model/customElements>
- **核实结论**：
  - `POST /v1/videos/image2video` 仅支持 `image`（首帧）与 `image_tail`（尾帧）等官方参数，**不支持顶层 `character_ref` 字段**；原先 `layers/L3_visual/providers/kling_v3.py` 与 `kling3.py` 传入的 `payload["character_ref"]` 为无效字段，会被服务端静默忽略。
  - **处理方式**：已删除两个 provider 中的 `payload["character_ref"]` 赋值，保留函数签名中的 `character_ref_path` 兼容参数并加注注释说明；角色一致性改由首帧文生图（`image_reference="face"` 注入参考图）配合 `first_frame_strategy=auto` 换场景重绘首帧保障。

---

## 五、与任务书不一致之处及理由

1. **字幕烧录在无 `libass`/`drawtext` 环境的 Pillow 兜底**：
   - 本机 macOS Homebrew 编译的 `ffmpeg` 未启用 `libass` 与 `libfreetype`（缺少 `ass`/`subtitles`/`drawtext` 滤镜），仅保留 `overlay`。
   - 为确保本机和容器环境都能稳定烧录简体中文安全区字幕（同时在支持 `libass` 的 Linux/Docker 生产镜像继续优先使用 `ass`），在 `layers/L5_postprod/captions.py` 增加了自动检测 `_ffmpeg_has_filter("ass")`，缺失时透明切换至 Pillow RGBA PNG + `ffmpeg overlay` 方案；未引入新依赖（复用项目已有 `Pillow`）。
2. **`scripts/smoke_real_e2e.py` 增加可选 `--fake`、`--choice`、`--output-dir` 参数**：
   - 任务书要求 `--theme`、`--style`、`--clips`、`--max-cost` 全部严格实现；额外补充 `--fake`（默认关闭）仅用于零费用验证脚本逻辑和生成本报告中的 `quality_report.md` 示例，默认不加 `--fake` 即跑真实 API 且双重校验 `--max-cost`。
3. **假管线模式下 `editor_mod.compress` 采用无损文件拷贝**：
   - 假管线中 `captions` 与 `mixer` 已输出规范 H.264 + AAC `-14 LUFS` 成片；`fakes.py` 保留拷贝跳过二次重压，既避免响度被重编码微偏移，又使 `test_web_api.py` 与本地冒烟在 3–6 秒内完成。
4. **3 个旧单测同步更新（commit `94d5349`）**：
   - `tests/test_caption_burn_config.py` 原断言 `enable_burn_captions is False`，`tests/test_prompt_safety.py` 原断言首帧伪影不重试（旧 `_TEXT_ARTIFACT_GUARD_BLOCKING=False`），`tests/test_text_normalizer.py` 的 mock 签名未含 `style` 且假设存在 `ass` 滤镜。以上均与第 1 轮新规格直接冲突，已在独立提交 `94d5349` 中同步。

---

## 六、验证结果汇总

- **后端全量测试**：`APP_LOG_DIR=/tmp/myaivideos_logs .venv/bin/python -m pytest -q`
  - **868 passed, 13 failed（全部为基线原有 13 个历史失败）, 1 skipped**；所有第 0 轮、W 轮与第 1 轮新增/更新用例（含 `test_generation_golden.py` 4/4、`test_web_api.py` 8/8、`test_fake_pipeline_round1.py` 2/2、`test_smoke_real_e2e.py` 3/3）100% 通过。
- **前端检查与构建**：`cd sl-vue && npm run type-check && npm test && npm run build`
  - `vue-tsc --noEmit` 0 错误；Vitest **8 files / 29 tests 全部通过**；`vite build` 构建成功。
- **假管线成片实测（`scripts/smoke_real_e2e.py --fake --clips 3 --choice 2`）**：
  - `ffprobe` 流检查：`[('video', 'h264', 540, 960, None, '14.291667'), ('audio', 'aac', None, None, '44100', '14.366236')]`（1 视频流 + 1 音频流）。
  - `ffmpeg -af ebur128=peak=true` 响度实测：Integrated **`-13.9 LUFS`**（落入 `-14 ± 1 LUFS` 目标区间），True Peak **`-2.9 dBFS`**（低于 `-1.5 dBTP` 上限）。
  - 首帧策略实测：Plan 2 三段（`data_room` → `studio_desk` → `studio_desk`）首帧来源依次为 `fresh` → `fresh` → `chain`。

---

## 七、遗留问题

1. **真实商业 API 端到端冒烟待用户运行**：按约定未在开发阶段消耗真实 API 费用，用户可使用 `scripts/smoke_real_e2e.py --theme "..." --clips 2 --max-cost 5` 在配置好 `.env` 后实测。
2. **音乐素材丰富度**：当前仓库内 5 首 BGM 与 5 个 SFX 均为程序化合成垫音，后续建议通过 `scripts/add_audio_asset.py` 导入商业授权 / CC0 实录音轨提升听感质感。
3. **可灵自定义主体（Custom Elements）接入**：若后续需要跨多镜头极高强度人物锁定，可在第 2 轮评估接入可灵 `/v1/advanced-custom-elements` 接口。
4. **历史基线 13 个失败单测**：仍为本轮之前即存在的历史债务（`test_image_to_video_tail.py`、`test_phase1/2/3/3_5/6.py`、`test_product_video.py`、`test_sprint3.py`），未在本轮范围内修改。

---

## 八、假管线成片 `quality_report.md` 示例

以下内容由 `scripts/smoke_real_e2e.py --theme "为什么很多人越自律越焦虑" --style hot_news_commentary --clips 3 --choice 2 --max-cost 5 --fake` 实际生成：

```markdown
# 成片质量报告

## 关键指标

| 指标 | 数值 |
| --- | --- |
| `total_clips` | 3 |
| `succeeded_clips` | 3 |
| `transition_type` | fade (0.30s) |
| `video_duration_after_transitions_sec` | 14.417 |
| `voiceover_sec` | 14.37 |
| `bgm_mood` | 赛博/科技 |
| `duration_sec` | 14.37 |
| `av_drift_sec` | -0.05 |
| `caption_count` | 6 |
| `caption_source` | tts_timestamps |
| `loudness_lufs` | -13.9 |
| `true_peak_db` | -2.9 |
| `file_size_mb` | 0.39 |
| `content_quality_score` | 88.0 |
| `vl_critic_score` | 86.0 |
| `estimated_cost_cny` | 1.83 |
| `mode` | fake |
| `theme` | 为什么很多人越自律越焦虑 |
| `style` | hot_news_commentary |

## 降级告警（0 项）

本次生成无降级项。
```
