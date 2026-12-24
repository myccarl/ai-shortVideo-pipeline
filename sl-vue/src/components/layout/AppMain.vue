<script setup lang="ts">
import { computed } from "vue";
import { useRoute } from "vue-router";

const route = useRoute();
const noPadding = computed(() => route.name === "canvas");
// W2 改版：工作台相关页面统一浅色，旧的画布/网格页暂保持深色
const light = computed(() => Boolean(route.meta.workbench) || route.matched?.length === 0);
</script>

<template>
  <main
    :class="[
      'flex-1 overflow-auto',
      light ? 'satin-pearl text-neutral-900' : 'satin-navy text-slate-100',
      noPadding ? '' : 'p-5 md:p-8',
    ]"
  >
    <slot />
  </main>
</template>
