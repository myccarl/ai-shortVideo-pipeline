<script setup lang="ts">
import { computed } from "vue";
import { formatClipStatus } from "@/types/web";

const props = defineProps<{ status: string }>();

const classMap: Record<string, string> = {
  pending: "bg-slate-800 text-slate-300 border-slate-700",
  in_progress: "bg-sky-500/20 text-sky-300 border-sky-500/40",
  waiting_review: "bg-amber-500/20 text-amber-300 border-amber-500/40",
  generated: "bg-amber-500/20 text-amber-300 border-amber-500/40",
  locked: "bg-emerald-500/20 text-emerald-300 border-emerald-500/40",
  done: "bg-emerald-500/20 text-emerald-300 border-emerald-500/40",
  dirty: "bg-rose-500/20 text-rose-300 border-rose-500/40",
  cancelled: "bg-slate-800/80 text-slate-400 border-slate-700",
  failed: "bg-rose-600/25 text-rose-200 border-rose-500/50",
};

const label = computed(() => formatClipStatus(props.status));
const classes = computed(() => classMap[props.status] ?? classMap.pending);
</script>

<template>
  <span :class="['inline-flex items-center px-2 py-0.5 rounded text-xs border', classes]">
    {{ label }}
  </span>
</template>
