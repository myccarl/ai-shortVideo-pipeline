<script setup lang="ts">
import { tx } from "@/i18n";
import type { ShotApproval } from "@/types/web";
defineProps<{ policy?: ShotApproval; stage: "frame" | "video" }>();
defineEmits<{ (e: "veto", value: boolean): void }>();
</script>

<template>
  <div v-if="policy && (policy.mode !== 'off' || policy.chosen)" class="rounded-lg bg-slate-50 p-2 text-xs text-slate-700 flex items-center flex-wrap gap-2">
    <strong v-if="policy.chosen">{{ tx("策略选用 {0}{1} · 可人工改选", [stage === 'frame' ? '#' : 'v', policy.chosen]) }}</strong>
    <span v-if="policy.mode === 'observe'">{{ tx("仅观察 · 由你选择") }}</span>
    <span v-else-if="policy.mode === 'paused'">{{ tx("策略已暂停 · 人工审核") }}</span>
    <template v-else-if="policy.mode === 'auto'">
      <span>{{ policy.veto ? tx("本镜仅人工审核") : tx("符合条件时自动选用，保留人工改选") }}</span>
      <button type="button" class="ml-auto underline text-blue-700" @click="$emit('veto', !policy.veto)">
        {{ policy.veto ? tx("允许自动选择") : tx("本镜改为人工") }}
      </button>
    </template>
  </div>
</template>
