<script setup lang="ts">
import { tx } from "@/i18n";
import { sceneLabel } from "@/utils/time";
// 画布节点：镜头文案（旁白 + 画面描述）
import { Handle, Position } from "@vue-flow/core";
import { formatClipStatus } from "@/types/web";
import { visualOf, type TextNodeData } from "./canvasGraph";
import { statusDotClass } from "./shotStatus";

defineProps<{ data: TextNodeData; selected?: boolean }>();
</script>

<template>
  <div
    :class="['cv-node night w-[260px] border border-white/15 bg-white px-5 pb-5 pt-4 text-left shadow-lg', selected ? 'outline outline-1 outline-offset-[5px] outline-gold-500' : '']"
    :data-testid="`cv-text-${data.shot.index}`"
  >
    <div class="flex items-baseline gap-2 border-b border-gold-300 pb-2 text-[12px] text-neutral-500">
      <span>{{ tx("镜头") }}</span>
      <span class="font-serif text-[34px] leading-8 text-neutral-900">{{ data.shot.no }}</span>
      <span class="ml-auto flex items-center gap-1.5"><span :class="['h-1.5 w-1.5 rounded-full', statusDotClass(data.shot.status)]" />{{ formatClipStatus(data.shot.status) }}</span>
      <span>{{ tx("{0} 秒", [data.shot.duration]) }}</span>
    </div>
    <p class="mt-3 font-serif text-[16px] leading-[27px] text-neutral-900 line-clamp-4">{{ data.shot.narration || tx("（无旁白）") }}</p>
    <p class="mt-2 text-[12px] leading-[18px] text-neutral-500 line-clamp-2">{{ sceneLabel(visualOf(data.shot), true) }}</p>
    <Handle v-if="data.assetTarget" id="asset" type="target" :position="Position.Top" />
    <Handle type="source" :position="Position.Right" />
  </div>
</template>
