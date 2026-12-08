<script setup lang="ts">
import { computed } from "vue";
import { useRoute } from "vue-router";

const route = useRoute();
const noPadding = computed(() => route.name === "canvas");
const isWorkbench = computed(() => Boolean(route.meta.workbench));
</script>

<template>
  <main
    :class="[
      'flex-1 overflow-auto',
      noPadding ? '' : 'p-5 md:p-6',
      isWorkbench ? 'bg-slate-950 text-slate-100' : 'bg-stone-50 text-stone-900',
    ]"
  >
    <slot />
  </main>
</template>
