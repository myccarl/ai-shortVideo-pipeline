<script setup lang="ts">
import { locale, tx } from "@/i18n";
import type { CostSummary } from "@/types/clip_node";

defineProps<{ summary: CostSummary | null; storyboardTitle?: string }>();
</script>

<template>
  <div
    class="bg-slate-900 border-b border-slate-800 px-6 py-3 flex items-center justify-between text-slate-100"
    :class="{ 'flex-wrap gap-3': locale === 'ru' }"
  >
    <div :class="{ 'min-w-0 break-words': locale === 'ru' }">
      <h2 class="font-serif text-base text-slate-100">{{ storyboardTitle || tx("（无标题）") }}</h2>
      <p v-if="summary" class="text-xs text-slate-400 mt-0.5">
        {{ tx("{0} 段 · 平均 ¥{1}/段", [summary.clip_count, summary.cost_per_clip_avg.toFixed(2)]) }}
      </p>
    </div>
    <div
      v-if="summary"
      class="flex items-center gap-6 text-right"
      :class="{ 'flex-wrap gap-y-2': locale === 'ru' }"
    >
      <div>
        <div class="text-xs text-slate-400">{{ tx("累计成本") }}</div>
        <div class="text-lg font-semibold text-slate-100">¥{{ summary.session_total_cny.toFixed(2) }}</div>
      </div>
      <div>
        <div class="text-xs text-slate-400">{{ tx("重生成") }}</div>
        <div class="text-base font-medium text-amber-400">¥{{ summary.regen_total_cny.toFixed(2) }}</div>
      </div>
      <div>
        <div class="text-xs text-slate-400">{{ tx("预计继续") }}</div>
        <div class="text-base font-medium text-slate-300">¥{{ summary.est_remaining_cny.toFixed(2) }}</div>
      </div>
    </div>
    <div v-else class="text-xs text-slate-400">{{ tx("无成本数据") }}</div>
  </div>
</template>
