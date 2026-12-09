<script setup lang="ts">
defineProps<{ label: string; value: string; hint?: string; tone?: "default" | "warn" | "danger" }>();
</script>

<template>
  <div class="flex flex-col gap-0.5">
    <div class="text-xs text-slate-400">{{ label }}</div>
    <div
      :class="[
        'text-sm font-medium',
        tone === 'warn' ? 'text-amber-600' : tone === 'danger' ? 'text-rose-400' : 'text-slate-100',
      ]"
    >
      {{ value }}
    </div>
    <div v-if="hint" class="text-[10px] text-slate-500">{{ hint }}</div>
  </div>
</template>
