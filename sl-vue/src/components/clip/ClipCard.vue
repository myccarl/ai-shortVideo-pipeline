<script setup lang="ts">
import { tx, txServer } from "@/i18n";
import { hintLabel } from "./hints";
import { computed, ref, watch } from "vue";
import { buildAuthorizedAssetUrl } from "@/api/webApi";
import StatusBadge from "./StatusBadge.vue";
import MetricTile from "./MetricTile.vue";
import type { ClipNodeData } from "@/types/clip_node";

const props = defineProps<{
  clip: ClipNodeData;
  size?: "compact" | "detail";
  clickable?: boolean;
}>();

const emit = defineEmits<{
  (event: "select", clipId: string): void;
  (event: "regenerate", clip: ClipNodeData): void;
}>();

const size = computed(() => props.size ?? "compact");
const imageFailed = ref(false);

watch(
  () => props.clip.preview.first_frame_url,
  () => {
    imageFailed.value = false;
  },
);

const firstFrameSrc = computed(() => buildAuthorizedAssetUrl(props.clip.preview.first_frame_url));
const videoSrc = computed(() => buildAuthorizedAssetUrl(props.clip.preview.video_url));

const driftTone = computed<"default" | "warn" | "danger">(() => {
  const absDrift = Math.abs(props.clip.timeline.drift_sec);
  if (absDrift > 1.2) return "danger";
  if (absDrift > 0.5) return "warn";
  return "default";
});

const costTone = computed<"default" | "warn">(() => {
  return props.clip.cost.clip_cny > 2.0 ? "warn" : "default";
});

function handleClick(): void {
  if (props.clickable) emit("select", props.clip.clip_id);
}
</script>

<template>
  <div
    :class="[
      'bg-slate-900 border rounded-xl overflow-hidden transition-shadow text-slate-100',
      props.clip.review.status === 'dirty' ? 'border-rose-500 border-2' : 'border-slate-800',
      props.clip.review.status === 'locked' ? 'border-emerald-500/60' : '',
      props.clickable ? 'cursor-pointer hover:border-indigo-500/60 hover:shadow-lg' : '',
    ]"
    @click="handleClick"
  >
    <div class="relative w-full bg-slate-950 aspect-[9/16]" :class="size === 'detail' ? 'max-h-96' : 'max-h-48'">
      <img
        v-if="firstFrameSrc && !imageFailed"
        :src="firstFrameSrc"
        :alt="tx('镜头 {0}', [props.clip.seq])"
        class="w-full h-full object-contain"
        @error="imageFailed = true"
      />
      <video
        v-else-if="videoSrc"
        :src="videoSrc"
        :controls="size === 'detail'"
        muted
        playsinline
        preload="metadata"
        class="w-full h-full object-contain bg-black"
      />
      <div v-else class="w-full h-full flex items-center justify-center text-slate-500 text-xs">{{ tx("暂无预览") }}</div>
      <div class="absolute inset-x-2 top-2 flex flex-wrap items-start justify-between gap-1 pointer-events-none">
        <StatusBadge :status="props.clip.review.status" />
        <div class="text-xs film bg-black/70 text-slate-100 px-1.5 py-0.5 rounded">
          {{ tx("镜头 {0}", [props.clip.seq]) }}
        </div>
      </div>
      <div
        v-if="props.clip.review.dirty_reason"
        class="absolute bottom-0 left-0 right-0 bg-rose-600/90 text-white text-xs px-2 py-1"
      >
        {{ txServer(props.clip.review.dirty_reason) }}
      </div>
    </div>

    <div class="p-3 border-b border-slate-800">
      <div class="text-xs text-slate-400 mb-1">{{ tx("旁白（{0} 字）", [props.clip.text.narration_segment.length]) }}</div>
      <p :class="['text-slate-100 leading-snug', size === 'compact' ? 'text-xs line-clamp-2' : 'text-sm']">
        {{ props.clip.text.narration_segment || tx("（空）") }}
      </p>
    </div>

    <div class="grid grid-cols-3 gap-3 p-3 border-b border-slate-800">
      <MetricTile
        :label="tx('视频')"
        :value="tx('{0} 秒', [props.clip.timeline.actual_video_sec])"
        :hint="tx('目标 {0}s', [props.clip.timeline.target_video_sec])"
      />
      <MetricTile :label="tx('估 TTS')" :value="tx('{0} 秒', [props.clip.timeline.est_tts_sec])" />
      <MetricTile
        :label="tx('漂移')"
        :value="tx('{0} 秒', [`${props.clip.timeline.drift_sec >= 0 ? '+' : ''}${props.clip.timeline.drift_sec}`])"
        :tone="driftTone"
        :hint="driftTone === 'danger' ? tx('超阈值') : driftTone === 'warn' ? tx('可补齐') : tx('正常')"
      />
    </div>

    <div class="p-3 flex items-center justify-between">
      <div class="flex items-center gap-3">
        <div>
          <div class="text-xs text-slate-400">{{ tx("本段成本") }}</div>
          <div :class="['text-sm font-medium', costTone === 'warn' ? 'text-amber-400' : 'text-slate-100']">
            ¥{{ props.clip.cost.clip_cny.toFixed(2) }}
          </div>
        </div>
        <div v-if="props.clip.cost.regen_count > 0">
          <div class="text-xs text-slate-400">{{ tx("重生") }}</div>
          <div class="text-sm font-medium text-amber-400">
            {{ tx("{0} 次", [props.clip.cost.regen_count]) }}
            <span v-if="props.clip.cost.regen_total_cny > 0" class="text-xs text-slate-400">
              (¥{{ props.clip.cost.regen_total_cny.toFixed(2) }})
            </span>
          </div>
        </div>
      </div>
      <div v-if="props.clip.dependencies.blocking_for.length > 0" class="text-xs text-slate-400">
        {{ tx("阻塞 -> {0}", [props.clip.dependencies.blocking_for.join("/")]) }}
      </div>
    </div>

    <div v-if="size === 'detail'" class="p-3 border-t border-slate-800 text-xs text-slate-300 space-y-1">
      <div v-if="props.clip.text.character_id"><span class="text-slate-500">{{ tx("角色：") }}</span>{{ props.clip.text.character_id }}</div>
      <div v-if="props.clip.text.environment_id"><span class="text-slate-500">{{ tx("场景：") }}</span>{{ props.clip.text.environment_id }}</div>
      <div v-if="props.clip.review.last_hints.length">
        <span class="text-slate-500">{{ tx("上次 hints：") }}</span>{{ props.clip.review.last_hints.map(hintLabel).join(", ") }}
      </div>
      <div v-if="props.clip.cost.risk_warning" class="text-amber-400">{{ tx("提示：{0}", [txServer(props.clip.cost.risk_warning)]) }}</div>
    </div>

    <div class="flex justify-end border-t border-slate-800 p-3">
      <button
        type="button"
        class="rounded-lg bg-indigo-600 px-3 py-1 text-xs font-medium text-white hover:bg-indigo-500 disabled:bg-slate-700 disabled:text-slate-400"
        :disabled="props.clip.review.status === 'in_progress' || props.clip.review.status === 'generating'"
        @click.stop="emit('regenerate', props.clip)"
      >
        {{ tx("重新生成") }}
      </button>
    </div>
  </div>
</template>
