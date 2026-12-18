<script setup lang="ts">
// 画布节点：成片（各镜头当前版本汇总）
import { Handle, Position } from "@vue-flow/core";
import type { FinalNodeData } from "./canvasGraph";

defineProps<{ data: FinalNodeData; selected?: boolean }>();
</script>

<template>
  <div :class="['cv-node', data.vertical ? 'w-[220px]' : 'w-[340px]']" data-testid="cv-final">
    <div class="text-[11px] text-neutral-500 mb-1">🎬 成片 · {{ data.shotCount }} 个镜头 · {{ data.totalDuration }}s</div>
    <div
      :class="[
        'relative rounded-2xl overflow-hidden border',
        data.vertical ? 'aspect-[9/16]' : 'aspect-video',
        data.url ? 'bg-black' : 'bg-neutral-50 border-dashed',
        selected ? 'border-[#0b57d0] ring-2 ring-[#0b57d0]/25' : 'border-black/10',
      ]"
    >
      <video v-if="data.url" :src="data.url" class="w-full h-full object-contain nodrag" controls playsinline preload="metadata" />
      <div v-else class="absolute inset-0 flex items-center justify-center text-xs text-neutral-400 px-4 text-center">所有镜头通过后自动合成</div>
    </div>
    <Handle type="target" :position="Position.Left" />
  </div>
</template>
