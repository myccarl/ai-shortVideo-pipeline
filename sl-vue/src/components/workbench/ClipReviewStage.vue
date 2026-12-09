<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { buildAuthorizedAssetUrl } from "@/api/webApi";
import ReviewOpsPanel from "@/components/clip/ReviewOpsPanel.vue";
import type { ClipNodeData } from "@/types/clip_node";
import { formatClipStatus, type ReviewClipPayload, type WebShot } from "@/types/web";

const props = defineProps<{
  shots: WebShot[];
  currentReviewIndex: number | null;
  status: string;
  submitting: boolean;
}>();

const emit = defineEmits<{
  (event: "review", index: number, payload: ReviewClipPayload): void;
}>();

const activePreviewIndex = ref<number>(props.currentReviewIndex ?? 0);

watch(
  () => props.currentReviewIndex,
  (val) => {
    if (val != null) activePreviewIndex.value = val;
  },
  { immediate: true },
);

const activeShot = computed<WebShot | null>(() => {
  if (!props.shots.length) return null;
  return (
    props.shots.find((s) => s.index === activePreviewIndex.value) ??
    props.shots[props.currentReviewIndex ?? 0] ??
    props.shots[0]
  );
});

const reviewTargetShot = computed<WebShot | null>(() => {
  if (props.currentReviewIndex == null) return null;
  return props.shots.find((s) => s.index === props.currentReviewIndex) ?? null;
});

const reviewClipNode = computed<ClipNodeData | null>(() => {
  const s = reviewTargetShot.value;
  if (!s) return null;
  const canAct = props.status === "reviewing" && !props.submitting;
  return {
    clip_id: s.clip_id || `clip_${s.clip_no}`,
    seq: s.clip_no,
    preview: {
      first_frame_url: "",
      video_url: buildAuthorizedAssetUrl(s.preview_url),
      tail_frame_url: "",
    },
    text: {
      narration_segment: s.narration_segment,
      visual_prompt: s.image_prompt,
      kling_prompt: s.kling_prompt,
      character_id: null,
      environment_id: null,
    },
    timeline: {
      target_video_sec: s.duration_sec,
      actual_video_sec: s.duration_sec,
      est_tts_sec: s.duration_sec,
      drift_sec: 0,
    },
    review: {
      status: s.status,
      regen_count: s.regen_count,
      locked_at: null,
      dirty_reason: s.dirty_reason,
      last_hints: [],
    },
    ops: {
      can_continue: canAct,
      can_regenerate: canAct,
      can_replace_first_frame: false,
      can_replace_tail_frame: false,
      can_edit_prompt: false,
      can_cancel: canAct,
    },
    cost: {
      clip_cny: s.estimated_cost_cny,
      regen_count: s.regen_count,
      regen_total_cny: s.estimated_cost_cny * s.regen_count,
      cost_breakdown: {},
      risk_warning: "",
    },
    dependencies: {
      depends_on: [],
      blocking_for: [],
      chain_from_tail: false,
    },
  };
});

function handleContinue(): void {
  if (props.currentReviewIndex == null) return;
  emit("review", props.currentReviewIndex, { action: "continue" });
}

function handleRegenerate(payload: { hints: string[]; customNote: string }): void {
  if (props.currentReviewIndex == null) return;
  emit("review", props.currentReviewIndex, {
    action: "regenerate",
    hints: payload.hints,
    note: payload.customNote,
  });
}

function handleCancel(): void {
  if (props.currentReviewIndex == null) return;
  emit("review", props.currentReviewIndex, { action: "cancel" });
}

function shotStatusLabel(st: string): string {
  return formatClipStatus(st);
}

function shotStatusClass(shot: WebShot): string {
  if (shot.status === "locked" || shot.status === "done") {
    return "bg-emerald-500/20 text-emerald-300";
  }
  if (shot.status === "waiting_review" || shot.status === "generated") {
    return "bg-amber-500/20 text-amber-300";
  }
  if (shot.status === "dirty") {
    return "bg-orange-500/20 text-orange-300";
  }
  if (shot.status === "in_progress") {
    return "bg-sky-500/20 text-sky-300";
  }
  if (shot.status === "failed") {
    return "bg-rose-500/20 text-rose-300";
  }
  return "bg-slate-800 text-slate-400";
}
</script>

<template>
  <div class="space-y-4">
    <!-- Clip strip -->
    <div class="bg-slate-900/90 border border-slate-800 rounded-xl p-3">
      <div class="text-xs text-slate-400 mb-2">片段列表（点击可切换预览）</div>
      <div class="flex gap-2 overflow-x-auto pb-1">
        <button
          v-for="shot in shots"
          :key="shot.index"
          type="button"
          :class="[
            'shrink-0 px-3 py-2 rounded-lg border text-left transition-colors min-w-[128px]',
            activeShot?.index === shot.index
              ? 'bg-indigo-600/20 border-indigo-500 text-indigo-100'
              : 'bg-slate-950/70 border-slate-800 text-slate-300 hover:border-slate-700',
          ]"
          @click="activePreviewIndex = shot.index"
        >
          <div class="flex items-center justify-between gap-2 text-xs font-medium">
            <span>镜头 #{{ shot.clip_no }}</span>
            <span
              :class="[
                'text-[10px] px-1.5 py-0.5 rounded',
                shotStatusClass(shot),
              ]"
            >
              {{ shotStatusLabel(shot.status) }}
            </span>
          </div>
          <div class="text-[11px] text-slate-400 mt-1 truncate max-w-[140px]">
            {{ shot.narration_segment || "无口播" }}
          </div>
        </button>
      </div>
    </div>

    <!-- Active preview + review controls -->
    <div class="grid grid-cols-1 xl:grid-cols-12 gap-4 items-start">
      <!-- Video preview -->
      <div class="xl:col-span-6 bg-slate-900/90 border border-slate-800 rounded-xl p-4 space-y-3">
        <div class="flex items-center justify-between">
          <h3 class="text-sm font-semibold text-slate-100">
            {{ activeShot ? `镜头 #${activeShot.clip_no} 预览` : "视频预览" }}
          </h3>
          <span v-if="activeShot" class="text-xs text-slate-400">
            {{ activeShot.duration_sec }} 秒 · 重生 {{ activeShot.regen_count }} 次
          </span>
        </div>

        <div class="relative rounded-lg overflow-hidden bg-black border border-slate-800 flex items-center justify-center min-h-[340px]">
          <video
            v-if="activeShot?.preview_url"
            :key="`${activeShot.preview_asset_id}-${activeShot.regen_count}`"
            :src="buildAuthorizedAssetUrl(activeShot.preview_url)"
            controls
            playsinline
            class="max-h-[480px] w-auto mx-auto"
          />
          <div v-else class="text-center p-6 space-y-2">
            <div
              v-if="status === 'generating' || status === 'postprod'"
              class="w-8 h-8 border-2 border-indigo-500 border-t-transparent rounded-full animate-spin mx-auto"
            />
            <p class="text-sm text-slate-300">
              {{
                status === "postprod"
                  ? "所有片段已锁定，正在进行配音、混音与成片合成..."
                  : "正在生成片段视频，请稍候..."
              }}
            </p>
          </div>
        </div>

        <div v-if="activeShot" class="space-y-1.5 text-xs bg-slate-950/70 rounded-lg p-3 border border-slate-800">
          <div class="text-slate-400">口播台词</div>
          <div class="text-slate-100 leading-relaxed">{{ activeShot.narration_segment || "—" }}</div>
          <div class="text-slate-400 pt-1">画面提示词</div>
          <div class="text-slate-300 leading-relaxed line-clamp-3">{{ activeShot.kling_prompt || activeShot.image_prompt || "—" }}</div>
        </div>
      </div>

      <!-- Review panel (reusing ReviewOpsPanel) -->
      <div class="xl:col-span-6 space-y-3">
        <div v-if="reviewClipNode && status === 'reviewing'" class="rounded-xl overflow-hidden text-stone-900">
          <ReviewOpsPanel
            :clip="reviewClipNode"
            @continue="handleContinue"
            @regenerate="handleRegenerate"
            @cancel="handleCancel"
          />
          <p class="text-[11px] text-slate-400 mt-2 px-1">
            点击「1.继续」锁定当前片段并生成下一段（最后一段通过后自动进入后期合成）；点击「2.重新生成」可叠加 13 项快捷标签或填写意见。
          </p>
        </div>

        <div
          v-else
          class="bg-slate-900/90 border border-slate-800 rounded-xl p-5 text-sm text-slate-300 space-y-2"
        >
          <div class="flex items-center gap-2 text-amber-300 font-medium">
            <span class="w-2.5 h-2.5 rounded-full bg-amber-400 animate-pulse" />
            <span>{{ status === "postprod" ? "后期合成进行中" : "片段生成进行中" }}</span>
          </div>
          <p class="text-xs text-slate-400 leading-relaxed">
            管线正在后台执行，请留意右侧实时消息流。生成完成后会自动弹出本段视频预览与审核按钮。
          </p>
        </div>
      </div>
    </div>
  </div>
</template>
