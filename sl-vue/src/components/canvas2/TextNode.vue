<script setup lang="ts">
// 画布节点：镜头文案（旁白 + 画面描述）
import { Handle, Position } from "@vue-flow/core";
import { formatClipStatus } from "@/types/web";
import type { TextNodeData } from "./canvasGraph";
import { statusDotClass } from "./shotStatus";

defineProps<{ data: TextNodeData; selected?: boolean }>();
</script>

<template>
  <div
    :class="['cv-node w-[260px] rounded-2xl bg-white border p-3 text-left', selected ? 'border-[#0b57d0] ring-2 ring-[#0b57d0]/20' : 'border-black/10']"
    :data-testid="`cv-text-${data.shot.index}`"
  >
    <div class="flex items-center gap-2 text-[11px] text-neutral-500">
      <span class="font-semibold text-neutral-800 text-[13px]">镜头 {{ data.shot.no }}</span>
      <span class="flex items-center gap-1"><span :class="['w-1.5 h-1.5 rounded-full', statusDotClass(data.shot.status)]" />{{ formatClipStatus(data.shot.status) }}</span>
      <span v-if="data.shot.isReviewing" class="px-1.5 rounded bg-amber-100 text-amber-700">审核中</span>
      <span class="ml-auto">{{ data.shot.duration }}s</span>
    </div>
    <p class="mt-2 text-[13px] leading-5 text-neutral-800 line-clamp-3">{{ data.shot.narration || "（无旁白）" }}</p>
    <p class="mt-1.5 text-[11px] leading-4 text-neutral-500 line-clamp-2">{{ data.shot.raw.kling_prompt || data.shot.raw.image_prompt || data.shot.scene }}</p>
    <Handle v-if="data.productTarget" id="product" type="target" :position="Position.Top" />
    <Handle type="source" :position="Position.Right" />
  </div>
</template>
