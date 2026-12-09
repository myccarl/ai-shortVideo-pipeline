<script setup lang="ts">
import type { CostSummary } from "@/types/clip_node";

defineProps<{ summary: CostSummary | null; storyboardTitle?: string }>();
</script>

<template>
  <div class="bg-slate-900 border-b border-slate-800 px-6 py-3 flex items-center justify-between text-slate-100">
    <div>
      <h2 class="text-base font-semibold text-slate-100">{{ storyboardTitle || "（无标题）" }}</h2>
      <p v-if="summary" class="text-xs text-slate-400 mt-0.5">
        {{ summary.clip_count }} 段 · 平均 ¥{{ summary.cost_per_clip_avg.toFixed(2) }}/段
      </p>
    </div>
    <div v-if="summary" class="flex items-center gap-6 text-right">
      <div>
        <div class="text-xs text-slate-400">累计成本</div>
        <div class="text-lg font-semibold text-slate-100">¥{{ summary.session_total_cny.toFixed(2) }}</div>
      </div>
      <div>
        <div class="text-xs text-slate-400">重生成</div>
        <div class="text-base font-medium text-amber-400">¥{{ summary.regen_total_cny.toFixed(2) }}</div>
      </div>
      <div>
        <div class="text-xs text-slate-400">预计继续</div>
        <div class="text-base font-medium text-slate-300">¥{{ summary.est_remaining_cny.toFixed(2) }}</div>
      </div>
    </div>
    <div v-else class="text-xs text-slate-400">无成本数据</div>
  </div>
</template>
