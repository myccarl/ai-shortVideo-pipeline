<script setup lang="ts">
import { computed } from "vue";
import { STATUS_BADGE_CLASSES, STATUS_LABELS, type WebProjectStatus } from "@/types/web";

const props = defineProps<{ status: WebProjectStatus | string }>();

const label = computed(() => STATUS_LABELS[props.status as WebProjectStatus] ?? props.status);
const classes = computed(
  () =>
    STATUS_BADGE_CLASSES[props.status as WebProjectStatus] ??
    "bg-slate-700/40 text-slate-300 border-slate-600/40",
);
</script>

<template>
  <span :class="['inline-flex items-center gap-1.5 px-2.5 py-0.5 text-xs font-medium rounded-full border', classes]">
    <span
      v-if="status === 'scripting' || status === 'generating' || status === 'postprod'"
      class="w-1.5 h-1.5 rounded-full bg-current animate-pulse"
    />
    {{ label }}
  </span>
</template>
