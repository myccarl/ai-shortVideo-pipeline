<script setup lang="ts">
import { computed } from "vue";
import {
  STATUS_BADGE_CLASSES,
  STATUS_LABELS,
  queueLabel,
  type GenerationQueueStatus,
  type WebProjectStatus,
} from "@/types/web";

const props = defineProps<{ status: WebProjectStatus | string; queue?: GenerationQueueStatus | null }>();

const queued = computed(() => queueLabel(props.queue));
const label = computed(() => queued.value || STATUS_LABELS[props.status as WebProjectStatus] || props.status);
const classes = computed(() =>
  queued.value
    ? "bg-amber-50 text-amber-700 border-amber-200"
    : (STATUS_BADGE_CLASSES[props.status as WebProjectStatus] ?? "bg-neutral-100 text-neutral-600 border-neutral-200"),
);
</script>

<template>
  <span :data-queued="queued ? 'true' : undefined" :class="['inline-flex items-center gap-1.5 px-2.5 py-0.5 text-xs font-medium rounded-full border', classes]">
    <span
      v-if="status === 'scripting' || status === 'generating' || status === 'postprod'"
      class="w-1.5 h-1.5 rounded-full bg-current animate-pulse"
    />
    {{ label }}
  </span>
</template>
