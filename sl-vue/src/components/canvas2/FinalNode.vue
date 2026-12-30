<script setup lang="ts">
import { tx } from "@/i18n";
// 画布节点：成片（各镜头当前版本汇总），装在午夜蓝的展示盒里
import { Handle, Position } from "@vue-flow/core";
import type { FinalNodeData } from "./canvasGraph";

defineProps<{ data: FinalNodeData; selected?: boolean }>();
</script>

<template>
  <div :class="['cv-node relative', data.vertical ? 'w-[290px]' : 'w-[420px]']" data-testid="cv-final">
    <div :class="['satin-navy !bg-screen p-2.5 shadow-2xl', selected ? 'outline outline-1 outline-offset-[5px] outline-gold-500' : '']">
      <div class="border border-gold-500/70 px-5 pb-1 pt-5">
        <div :class="['relative overflow-hidden', data.vertical ? 'aspect-[9/16]' : 'aspect-video', data.url ? 'bg-neutral-950' : 'bg-white/5']">
          <video v-if="data.url" :src="data.url" class="nodrag h-full w-full object-contain" controls playsinline preload="metadata" />
          <div v-else class="absolute inset-0 flex items-center justify-center px-8 text-center font-serif text-[16px] leading-7 text-slate-300">{{ tx("镜头全部通过后自动合成") }}</div>
        </div>
        <div class="py-4 text-center">
          <p class="font-serif text-[24px] leading-8 tracking-[0.3em] indent-[0.3em] text-white">{{ tx("成片") }}</p>
          <p class="mt-1 text-[12px] text-white">{{ tx("{0} 个镜头 · {1} 秒", [data.shotCount, data.totalDuration]) }}</p>
          <p v-if="data.url && data.draftCount" class="mt-1 text-[12px] text-white" data-testid="cv-final-drafts">{{ tx("{0} 镜还是样片", [data.draftCount]) }}</p>
        </div>
      </div>
    </div>
    <Handle type="target" :position="Position.Left" />
  </div>
</template>
