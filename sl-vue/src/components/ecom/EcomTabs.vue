<script setup lang="ts">
import { RouterLink } from "vue-router";

const tabs = [
  { to: "/ecom", label: "带货视频" },
  { to: "/ecom/products", label: "商品库" },
  { to: "/ecom/brand", label: "品牌包" },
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
        active === t.to ? 'border-[#0b57d0] text-[#0b57d0] font-medium' : 'border-transparent text-neutral-600 hover:text-neutral-900',
      ]"
    >
      {{ t.label }}
    </RouterLink>
  </nav>
</template>
