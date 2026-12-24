<script setup lang="ts">
import { tx } from "@/i18n";
import { RouterLink } from "vue-router";

const tabs = [
  { to: "/ecom", label: tx("带货视频") },
  { to: "/ecom/products", label: tx("商品库") },
  { to: "/ecom/brand", label: tx("品牌包") },
];
defineProps<{ active: string }>();
</script>

<template>
  <nav class="flex gap-1 border-b border-neutral-200 text-sm" data-testid="ecom-tabs">
    <RouterLink
      v-for="t in tabs"
      :key="t.to"
      :to="t.to"
      :class="[
        'px-3 py-2 -mb-px border-b-2 transition-colors',
        active === t.to ? 'border-gold-500 text-neutral-900' : 'border-transparent text-neutral-600 hover:text-neutral-900',
      ]"
    >
      {{ t.label }}
    </RouterLink>
  </nav>
</template>
