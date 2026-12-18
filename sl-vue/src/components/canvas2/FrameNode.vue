<script setup lang="ts">
// 画布节点：首帧图（图生视频的输入）
import { Handle, Position } from "@vue-flow/core";
import type { FrameNodeData } from "./canvasGraph";

defineProps<{ data: FrameNodeData; selected?: boolean }>();
</script>

<template>
  <div :class="['cv-node w-[200px]', selected ? 'cv-selected' : '']" :data-testid="`cv-frame-${data.shot.index}`">
    <div class="text-[11px] text-neutral-500 mb-1">🖼 首帧 · 镜头 {{ data.shot.no }}</div>
    <div :class="['rounded-xl overflow-hidden bg-neutral-100 border', selected ? 'border-[#0b57d0] ring-2 ring-[#0b57d0]/20' : 'border-black/10']">
      <img :src="data.url" alt="" class="w-full h-auto block" draggable="false" />
    </div>
    <Handle type="target" :position="Position.Left" />
    <Handle type="source" :position="Position.Right" />
  </div>
</template>
