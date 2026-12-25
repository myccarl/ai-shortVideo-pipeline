<script setup lang="ts">
import { tx } from "@/i18n";
</script>

<template>
  <div>
    <h2 class="font-serif text-xl mb-2">{{ tx("会话历史") }}</h2>
    <div class="text-slate-300">{{ tx("F3 实现（拉 generation_sessions 列表 + clip_review_events 时间线）。") }}</div>
  </div>
</template>
