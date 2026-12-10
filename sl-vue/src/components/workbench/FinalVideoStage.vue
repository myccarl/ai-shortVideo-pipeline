<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { buildAuthorizedAssetUrl } from "@/api/webApi";
import type { WebFinalVideo } from "@/types/web";

const props = defineProps<{
  finalVideo: WebFinalVideo;
  submitting: boolean;
}>();

const emit = defineEmits<{
  (event: "submit-score", score: number): void;
}>();

const selectedScore = ref<number>(props.finalVideo.final_score ?? 8);

watch(
  () => props.finalVideo.final_score,
  (val) => {
    if (val != null) selectedScore.value = val;
  },
);

const scores = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10];

const METRIC_LABELS: Record<string, string> = {
  duration_sec: "成片时长 (s)",
  voiceover_sec: "配音时长 (s)",
  av_drift_sec: "音画漂移 (s)",
  loudness_lufs: "整体响度 (LUFS)",
  true_peak_db: "真峰值 (dBTP)",
  caption_count: "字幕条数",
  file_size_mb: "文件体积 (MB)",
  total_clips: "总片段数",
  succeeded_clips: "成功片段数",
  content_quality_score: "内容评分",
  vl_critic_score: "视觉评审分",
  transition_type: "转场效果",
  bgm_mood: "配乐情绪",
  caption_source: "字幕时间来源",
  video_duration_after_transitions_sec: "转场后视频时长 (s)",
  native_ambience: "原生环境声",
  estimated_cost_cny: "预估费用 (¥)",
};

const VALUE_LABELS: Record<string, string> = {
  tts_timestamps: "配音逐字时间戳",
  whisper: "语音识别对齐",
  char_weighted: "按字数估算",
};

// 结构化指标单独成表，不放进数字卡片
const STRUCTURED_METRICS = new Set(["clip_providers", "first_frame_candidates", "clip_consistency_scores"]);

interface ClipProviderRow {
  clip: string;
  provider: string;
  model: string;
  duration_sec: number;
  ref_images: number;
  native_audio: boolean;
  cost_cny: number;
  candidates: string;
  consistency: string;
}

const clipRows = computed<ClipProviderRow[]>(() => {
  const m = (qualityReport.value?.metrics ?? {}) as Record<string, unknown>;
  const providers = (m.clip_providers ?? {}) as Record<string, Record<string, unknown>>;
  const cands = (m.first_frame_candidates ?? {}) as Record<string, { score: number | null; picked: boolean }[]>;
  const consistency = (m.clip_consistency_scores ?? {}) as Record<string, number>;
  return Object.keys(providers)
    .sort((a, b) => Number(a.split("_")[1]) - Number(b.split("_")[1]))
    .map((key) => {
      const p = providers[key] ?? {};
      const list = cands[key] ?? [];
      const picked = list.find((c) => c.picked);
      return {
        clip: key.replace("clip_", "#"),
        provider: String(p.provider ?? ""),
        model: String(p.model ?? ""),
        duration_sec: Number(p.duration_sec ?? 0),
        ref_images: Number(p.ref_images ?? 0),
        native_audio: Boolean(p.native_audio),
        cost_cny: Number(p.cost_cny ?? 0),
        candidates: list.length ? `${list.length} 选 1（${picked?.score ?? "-"}）` : "—",
        consistency: consistency[key] != null ? String(consistency[key]) : "—",
      };
    });
});

const qualityReport = computed(() => props.finalVideo.quality_report ?? null);

const metricEntries = computed(() => {
  const m = qualityReport.value?.metrics ?? {};
  return Object.entries(m)
    .filter(([key]) => !STRUCTURED_METRICS.has(key))
    .map(([key, val]) => ({
      key,
      label: METRIC_LABELS[key] ?? key,
      value: typeof val === "object" ? JSON.stringify(val) : VALUE_LABELS[String(val)] ?? String(val),
    }));
});
</script>

<template>
  <div class="grid grid-cols-1 xl:grid-cols-12 gap-5 items-start">
    <!-- Final video player -->
    <div class="xl:col-span-6 bg-slate-900/90 border border-slate-800 rounded-xl p-4 space-y-3">
      <div class="flex items-center justify-between gap-2">
        <h2 class="text-base font-semibold text-slate-100">最终成片</h2>
        <a
          v-if="finalVideo.download_url"
          :href="buildAuthorizedAssetUrl(finalVideo.download_url)"
          class="px-3.5 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-medium transition-colors"
        >
          下载成片 MP4
        </a>
      </div>

      <div class="rounded-lg overflow-hidden bg-black border border-slate-800 flex items-center justify-center min-h-[360px]">
        <video
          v-if="finalVideo.url"
          :src="buildAuthorizedAssetUrl(finalVideo.url)"
          :poster="finalVideo.cover_url ? buildAuthorizedAssetUrl(finalVideo.cover_url) : undefined"
          controls
          playsinline
          class="max-h-[520px] w-auto mx-auto"
        />
        <div v-else class="text-sm text-slate-400 p-8">成片视频暂不可用</div>
      </div>
    </div>

    <!-- Metadata + quality report + cover + 1-10 rating -->
    <div class="xl:col-span-6 space-y-4">
      <div class="bg-slate-900/90 border border-slate-800 rounded-xl p-4 space-y-3">
        <div class="flex items-start justify-between gap-3">
          <div>
            <div class="text-xs text-slate-400">推荐标题</div>
            <h3 class="text-base font-semibold text-slate-100 mt-0.5">
              {{ finalVideo.title || "未命名成片" }}
            </h3>
          </div>
          <div
            v-if="finalVideo.quality_score != null"
            class="shrink-0 px-3 py-1 rounded-lg bg-indigo-500/20 border border-indigo-500/30 text-indigo-200 text-xs font-mono"
          >
            质检 {{ finalVideo.quality_score.toFixed(1) }} 分
          </div>
        </div>

        <div v-if="finalVideo.tags.length" class="flex flex-wrap gap-1.5">
          <span
            v-for="tag in finalVideo.tags"
            :key="tag"
            class="px-2 py-0.5 rounded-full bg-slate-800 border border-slate-700 text-xs text-slate-300"
          >
            #{{ tag }}
          </span>
        </div>

        <div v-if="finalVideo.cover_url" class="pt-2">
          <div class="text-xs text-slate-400 mb-1.5">封面预览</div>
          <img
            :src="buildAuthorizedAssetUrl(finalVideo.cover_url)"
            alt="成片封面"
            class="max-h-56 rounded-lg border border-slate-700 object-cover"
          />
        </div>
      </div>

      <!-- Quality report card -->
      <div
        v-if="qualityReport"
        data-testid="quality-report-card"
        class="bg-slate-900/90 border border-slate-800 rounded-xl p-4 space-y-3"
      >
        <div class="flex items-center justify-between gap-2">
          <h3 class="text-sm font-semibold text-slate-100">质量报告</h3>
          <span
            v-if="qualityReport.warnings.length === 0"
            class="px-2.5 py-0.5 rounded-full bg-emerald-500/15 border border-emerald-500/30 text-emerald-300 text-xs"
          >
            无降级项
          </span>
          <span
            v-else
            class="px-2.5 py-0.5 rounded-full bg-amber-500/15 border border-amber-500/30 text-amber-300 text-xs"
          >
            {{ qualityReport.warnings.length }} 项降级告警
          </span>
        </div>

        <div v-if="metricEntries.length" class="grid grid-cols-2 sm:grid-cols-3 gap-2">
          <div
            v-for="item in metricEntries"
            :key="item.key"
            class="rounded-lg bg-slate-950/70 border border-slate-800 px-3 py-2"
          >
            <div class="text-[11px] text-slate-400 truncate">{{ item.label }}</div>
            <div class="text-sm font-mono font-semibold text-slate-100 mt-0.5 truncate">{{ item.value }}</div>
          </div>
        </div>

        <div v-if="clipRows.length" class="space-y-1.5" data-testid="clip-provider-table">
          <div class="text-xs text-slate-300 font-medium">逐段生成明细</div>
          <div class="overflow-x-auto rounded-lg border border-slate-800">
            <table class="w-full text-[11px] text-slate-300">
              <thead class="bg-slate-950/80 text-slate-400">
                <tr>
                  <th class="px-2 py-1.5 text-left font-medium">镜头</th>
                  <th class="px-2 py-1.5 text-left font-medium">模型</th>
                  <th class="px-2 py-1.5 text-right font-medium">时长</th>
                  <th class="px-2 py-1.5 text-right font-medium">参考图</th>
                  <th class="px-2 py-1.5 text-left font-medium">首帧候选</th>
                  <th class="px-2 py-1.5 text-center font-medium">原生音频</th>
                  <th class="px-2 py-1.5 text-right font-medium">费用</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="row in clipRows" :key="row.clip" class="border-t border-slate-800">
                  <td class="px-2 py-1.5 font-mono">{{ row.clip }}</td>
                  <td class="px-2 py-1.5" :title="row.model">{{ row.provider }}</td>
                  <td class="px-2 py-1.5 text-right font-mono">{{ row.duration_sec }}s</td>
                  <td class="px-2 py-1.5 text-right font-mono">{{ row.ref_images }}</td>
                  <td class="px-2 py-1.5">{{ row.candidates }}</td>
                  <td class="px-2 py-1.5 text-center">{{ row.native_audio ? "有" : "—" }}</td>
                  <td class="px-2 py-1.5 text-right font-mono">¥{{ row.cost_cny.toFixed(2) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>

        <div v-if="qualityReport.warnings.length" class="space-y-1.5">
          <div class="text-xs text-amber-300 font-medium">降级明细</div>
          <div
            v-for="(w, idx) in qualityReport.warnings"
            :key="`${w.code}-${idx}`"
            class="rounded-lg bg-amber-500/10 border border-amber-500/25 px-3 py-2 text-xs text-amber-200 flex items-start gap-2"
          >
            <span class="font-mono text-[11px] px-1.5 py-0.5 rounded bg-amber-500/20 text-amber-200 shrink-0">
              {{ w.code }}
            </span>
            <span class="leading-relaxed">{{ w.message }}</span>
          </div>
        </div>
      </div>

      <!-- 1-10 rating card -->
      <div class="bg-slate-900/90 border border-slate-800 rounded-xl p-4 space-y-3">
        <div class="flex items-center justify-between">
          <div>
            <h3 class="text-sm font-semibold text-slate-100">为本次成片打分（1–10 分）</h3>
            <p class="text-xs text-slate-400 mt-0.5">≥ 6 分将自动沉淀到创作偏好库，帮助后续视频越做越好。</p>
          </div>
          <span
            v-if="finalVideo.final_score != null"
            class="px-2.5 py-1 rounded-full bg-emerald-500/20 text-emerald-300 text-xs font-semibold"
          >
            已评 {{ finalVideo.final_score }} 分
          </span>
        </div>

        <div class="grid grid-cols-5 sm:grid-cols-10 gap-1.5">
          <button
            v-for="n in scores"
            :key="n"
            type="button"
            :class="[
              'py-2 rounded-lg text-sm font-mono font-semibold border transition-colors',
              selectedScore === n
                ? 'bg-indigo-600 border-indigo-400 text-white'
                : 'bg-slate-950/70 border-slate-700 text-slate-300 hover:border-indigo-500/60',
            ]"
            @click="selectedScore = n"
          >
            {{ n }}
          </button>
        </div>

        <div class="flex justify-end">
          <button
            type="button"
            :disabled="submitting"
            class="px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 disabled:bg-slate-700 text-white text-xs font-medium transition-colors"
            @click="emit('submit-score', selectedScore)"
          >
            {{ submitting ? "提交中..." : `提交 ${selectedScore} 分` }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>
