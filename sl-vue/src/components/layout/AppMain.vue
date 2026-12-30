<script setup lang="ts">
import { computed } from "vue";
import { useRoute } from "vue-router";

const route = useRoute();
const cinema = computed(() => route.name === "projects" || route.name === "effects");
const noPadding = computed(() => route.name === "canvas" || cinema.value);
// 工作台页面用夜场配色；旧的画布、网格页按原来的深色样式写，留在 satin-navy 里
const stage = computed(() => Boolean(route.meta.workbench) || route.matched?.length === 0);
</script>

<template>
  <main
    :class="[
      'flex-1 overflow-auto',
      cinema ? 'flip bg-[#fff] text-white' : stage ? 'stage text-neutral-900' : 'flip bg-[#fff] text-slate-100',
      noPadding ? '' : 'p-5 md:p-8',
    ]"
  >
    <slot />
  </main>
</template>
