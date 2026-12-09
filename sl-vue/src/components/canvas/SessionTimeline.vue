<script setup lang="ts">
import { computed } from "vue";
import type { ClipReviewEvent } from "@/types/events";
import { formatTime } from "@/utils/time";

const props = defineProps<{
  events: ClipReviewEvent[];
  loading?: boolean;
  highlightedClipIndex?: number | null;
}>();

const emit = defineEmits<{ (event: "select-clip", clipIndex: number): void }>();

const STAGE_ICONS: Record<string, string> = {
  session: "📦",
  character: "👤",
  scene: "🏞️",
  refimg: "🖼️",
  storyboard: "📋",
  clip: "🎬",
  final: "🎞️",
};

const DECISION_TONE: Record<string, string> = {
  created: "text-slate-300",
  continue: "text-emerald-400",
  approved: "text-emerald-400",
  locked: "text-emerald-300",
  completed: "text-emerald-300",
  regen: "text-amber-400",
  cancel: "text-slate-400",
  rejected: "text-rose-400",
  failed: "text-rose-400",
};

const sorted = computed(() => [...props.events].sort((a, b) => a.id - b.id));

function fmtTime(iso: string): string {
  return formatTime(iso) || iso;
}

function isHighlighted(event: ClipReviewEvent): boolean {
  return props.highlightedClipIndex != null && event.clip_index === props.highlightedClipIndex;
}

function clickEvent(event: ClipReviewEvent): void {
  if (event.clip_index != null) emit("select-clip", event.clip_index);
}
</script>

<template>
  <aside class="w-72 bg-slate-900 border-l border-slate-800 flex flex-col h-full text-slate-200">
    <div class="px-4 py-3 border-b border-slate-800">
      <h3 class="text-sm font-semibold text-slate-100">审核轨迹</h3>
      <p class="text-xs text-slate-400 mt-0.5">{{ sorted.length }} 条事件</p>
    </div>

    <div class="flex-1 overflow-y-auto px-2 py-2 space-y-1">
      <div v-if="loading" class="text-xs text-slate-400 px-2 py-4">加载中...</div>
      <div v-else-if="sorted.length === 0" class="text-xs text-slate-500 px-2 py-4">无事件</div>
      <div
        v-for="event in sorted"
        :key="event.id"
        :data-testid="event.clip_index != null ? `timeline-clip-${event.clip_index}` : `timeline-event-${event.id}`"
        :class="[
          'px-2.5 py-2 rounded-lg text-xs cursor-pointer transition-colors border',
          isHighlighted(event)
            ? 'bg-brand-50/15 border-indigo-500/60'
            : 'border-transparent hover:bg-slate-800/70',
        ]"
        @click="clickEvent(event)"
      >
        <div class="flex items-center justify-between gap-2">
          <div class="flex items-center gap-1.5">
            <span class="text-base">{{ STAGE_ICONS[event.stage] ?? "•" }}</span>
            <span class="text-slate-400">{{ event.stage }}</span>
            <span :class="['font-medium', DECISION_TONE[event.decision] ?? 'text-slate-200']">
              {{ event.decision }}
            </span>
          </div>
          <span class="text-slate-500 text-[10px]">{{ fmtTime(event.created_at) }}</span>
        </div>
        <div v-if="event.clip_index != null" class="text-slate-400 mt-0.5">镜头 {{ event.clip_index }}</div>
        <div v-if="event.comment" class="text-slate-200 mt-0.5 line-clamp-2">{{ event.comment }}</div>
        <div v-if="event.hints && event.hints.length" class="flex flex-wrap gap-1 mt-1">
          <span
            v-for="hint in event.hints"
            :key="hint"
            class="px-1.5 py-0.5 bg-indigo-500/20 text-indigo-200 rounded text-[10px]"
          >
            {{ hint }}
          </span>
        </div>
      </div>
    </div>
  </aside>
</template>
