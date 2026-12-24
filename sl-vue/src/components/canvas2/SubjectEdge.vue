<script setup lang="ts">
// 从文案左侧的空隙绕到目标行上方，避免下方镜头的连线穿过上一行的首帧图。
import { computed } from "vue";
import { BaseEdge, type EdgeProps } from "@vue-flow/core";

const props = defineProps<EdgeProps>();
const route = computed(() => {
  const { sourceX: x, sourceY: y, targetX: tx, targetY: ty } = props;
  const lane = Number(props.data?.lane || 0);
  const gutter = x + 24 + 18 * lane;
  const above = ty - 28 - 21 * lane;
  const dy = Math.sign(above - y);
  const dx = Math.sign(tx - gutter);
  const r = Math.min(10, Math.abs(above - y) / 2, Math.abs(tx - gutter) / 2);
  return {
    path: [
      `M ${x} ${y} H ${gutter - r} Q ${gutter} ${y} ${gutter} ${y + dy * r}`,
      `V ${above - dy * r} Q ${gutter} ${above} ${gutter + dx * r} ${above}`,
      `H ${tx - dx * r} Q ${tx} ${above} ${tx} ${above + r} V ${ty}`,
    ].join(" "),
    labelX: (gutter + tx) / 2,
    labelY: above,
  };
});
</script>

<template>
  <BaseEdge
    :id="id" v-bind="route" :label="label"
    :label-show-bg="true" :label-bg-style="{ fill: '#f7e9d8' }"
    :label-bg-padding="[6, 3]" :label-bg-border-radius="6"
    :label-style="{ fontSize: '13px', fontWeight: 500, fill: '#7d4818' }"
  />
</template>
