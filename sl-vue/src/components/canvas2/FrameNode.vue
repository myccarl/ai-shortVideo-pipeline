<script setup lang="ts">
// 画布节点：首帧图（图生视频的输入）。还没拍的镜头可以先出几张、挑一张再拍视频。
import { Handle, Position } from "@vue-flow/core";
import type { FrameNodeData } from "./canvasGraph";

defineProps<{ data: FrameNodeData; selected?: boolean }>();
</script>

<template>
  <div :class="['cv-node w-[200px]', selected ? 'cv-selected' : '']" :data-testid="`cv-frame-${data.shot.index}`">
    <div class="flex items-center gap-1 text-[11px] text-neutral-500 mb-1">
      <span>🖼 首帧 · 镜头 {{ data.shot.no }}</span>
      <span v-if="data.shot.raw.frame_pick_stale" class="ml-auto text-amber-800">#{{ data.picked }} 已过期</span>
      <span v-else-if="data.picked" class="ml-auto px-1.5 rounded-full bg-[#0b57d0]/10 text-[#0b57d0]" :data-testid="`cv-frame-picked-${data.shot.index}`">已挑 #{{ data.picked }}</span>
      <span v-else-if="data.optionCount" class="ml-auto px-1.5 rounded-full bg-amber-100 text-amber-700">{{ data.optionCount }} 张待挑</span>
    </div>
    <div :class="['rounded-xl overflow-hidden bg-neutral-100 border', selected ? 'border-[#0b57d0] ring-2 ring-[#0b57d0]/20' : 'border-black/10']">
      <img v-if="data.url" :src="data.url" alt="" class="w-full h-auto block" draggable="false" />
      <div v-else-if="data.optionUrls.length" class="grid grid-cols-2 gap-0.5">
        <img v-for="u in data.optionUrls" :key="u" :src="u" alt="" class="w-full aspect-square object-cover block" draggable="false" />
      </div>
      <div v-else class="h-[120px] flex flex-col items-center justify-center gap-1 text-[11px] text-neutral-400 text-center px-3">
        <span class="text-lg">＋</span>
        <span v-if="data.pickable">先出几张挑一张，再拍视频</span>
        <span v-else>拍视频时自动出图</span>
      </div>
    </div>
    <Handle type="target" :position="Position.Left" />
    <Handle v-if="data.shot.raw.subject_refs?.length" id="product" type="target" :position="Position.Top" />
    <Handle type="source" :position="Position.Right" />
  </div>
</template>
