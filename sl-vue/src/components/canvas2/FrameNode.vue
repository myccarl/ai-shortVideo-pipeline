<script setup lang="ts">
import { tx } from "@/i18n";
// 画布节点：首帧图（图生视频的输入）。还没拍的镜头可以先出几张、挑一张再拍视频。
import { Handle, Position } from "@vue-flow/core";
import type { FrameNodeData } from "./canvasGraph";

defineProps<{ data: FrameNodeData; selected?: boolean }>();
</script>

<template>
  <div :class="['cv-node w-[200px]', selected ? 'cv-selected' : '']" :data-testid="`cv-frame-${data.shot.index}`">
    <div class="flex items-center gap-1 text-[11px] text-slate-300 mb-1.5">
      <span>{{ tx("首帧") }}</span>
      <span v-if="data.shot.raw.frame_pick_stale" class="ml-auto text-amber-300">{{ tx("#{0} 已过期", [data.picked]) }}</span>
      <span v-else-if="data.shot.raw.frame_pick_next" class="ml-auto px-1.5 rounded-sm bg-gold-200 text-neutral-900" :data-testid="`cv-frame-next-${data.shot.index}`">{{ tx("#{0} 待重拍", [data.picked]) }}</span>
      <span v-else-if="data.picked" class="ml-auto px-1.5 rounded-sm bg-blue-100 text-blue-600" :data-testid="`cv-frame-picked-${data.shot.index}`">{{ tx("已挑 #{0}", [data.picked]) }}</span>
      <span v-else-if="data.optionCount" class="ml-auto px-1.5 rounded-sm bg-amber-100 text-amber-700">{{ tx("{0} 张待挑", [data.optionCount]) }}</span>
    </div>
    <div :class="['overflow-hidden bg-white p-2 shadow-lg', selected ? 'outline outline-1 outline-offset-[5px] outline-gold-500' : '']">
      <img v-if="data.url" :src="data.url" alt="" class="w-full h-auto block" draggable="false" />
      <div v-else-if="data.optionUrls.length" class="grid grid-cols-2 gap-0.5">
        <img v-for="u in data.optionUrls" :key="u" :src="u" alt="" class="w-full aspect-square object-cover block" draggable="false" />
      </div>
      <div v-else class="h-[120px] flex flex-col items-center justify-center gap-1 text-[11px] text-neutral-500 text-center px-3">
        <span class="text-lg">＋</span>
        <span v-if="data.pickable">{{ tx("先出几张挑一张，再拍视频") }}</span>
        <span v-else>{{ tx("拍视频时自动出图") }}</span>
      </div>
    </div>
    <Handle type="target" :position="Position.Left" />
    <Handle v-if="data.assetTarget" id="asset" type="target" :position="Position.Top" />
    <Handle type="source" :position="Position.Right" />
  </div>
</template>
