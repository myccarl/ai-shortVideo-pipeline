<script setup lang="ts">
import { tx, txServer } from "@/i18n";
// 画布节点：本片主角。整幅竖版肖像，是画布上最大的一张人像。
import { Handle, Position } from "@vue-flow/core";
import type { CharacterNodeData } from "./canvasGraph";

defineProps<{ data: CharacterNodeData; selected?: boolean }>();
</script>

<template>
  <div class="cv-node w-[210px] text-center" data-testid="cv-character">
    <div :class="['relative aspect-[3/4] bg-white shadow-xl', selected ? 'outline outline-1 outline-offset-[5px] outline-gold-500' : '']">
      <img v-if="data.imageUrl" :src="data.imageUrl" :alt="data.character.title" class="h-full w-full object-cover object-top" draggable="false" />
      <div v-else class="flex h-full w-full items-center justify-center bg-blush-100 font-serif text-7xl text-blush-600">{{ data.character.title.slice(0, 1) }}</div>
      <Handle type="source" :position="Position.Right" class="cv-handle-character" />
    </div>
    <p class="mt-4 truncate font-serif text-[21px] leading-7 tracking-[0.08em] text-white" :title="txServer(data.character.title)">{{ txServer(data.character.title) }}</p>
    <p v-if="data.character.stale" class="mt-1 text-[12px] font-medium text-amber-300">{{ tx("有新定妆照") }}</p>
    <p v-else class="mt-1 text-[12px] text-slate-300">{{ tx("主角 · {0} 个镜头", [data.count]) }}</p>
  </div>
</template>
