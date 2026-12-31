<script setup lang="ts">
import "./guided.css";
import { tx } from "@/i18n";

const props = defineProps<{ at: 0 | 1 | 2 | 3 }>();
const steps = [tx("传图"), tx("报价"), tx("拍摄"), tx("收片")];
</script>

<template>
  <ol class="gv gv-steps" :aria-label="tx('做片步骤')">
    <li v-for="(s, i) in steps" :key="s" :data-past="i < props.at || undefined" :aria-current="i === props.at ? 'step' : undefined">{{ s }}</li>
  </ol>
</template>
