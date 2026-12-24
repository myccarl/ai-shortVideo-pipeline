<script setup lang="ts">
import { tx } from "@/i18n";
// 画布节点：场景像一扇窗，横幅实景加一圈细金线；道具像展签，小图托在白台上，名字在右边。
import { Handle, Position } from "@vue-flow/core";
import { productImageUrl } from "@/api/webApi";
import type { SubjectNodeData } from "./canvasGraph";

defineProps<{ data: SubjectNodeData; selected?: boolean }>();
</script>

<template>
  <div v-if="data.subject.kind === 'place'" class="cv-node w-[210px] text-center" :data-testid="`cv-subject-${data.subject.id}`">
    <div :class="['relative aspect-video bg-neutral-900 shadow-xl', selected ? 'outline outline-1 outline-offset-[5px] outline-gold-500' : '']">
      <img :src="productImageUrl(data.subject.id, data.subject.version)" :alt="data.subject.title" class="h-full w-full object-cover" draggable="false" />
      <span class="pointer-events-none absolute inset-[7px] border border-gold-200/60" aria-hidden="true" />
      <Handle type="source" :position="Position.Right" class="cv-handle-material" />
    </div>
    <p class="mt-3 truncate font-serif text-[17px] leading-6 tracking-[0.06em] text-white" :title="data.subject.title">{{ data.subject.title }}</p>
    <p v-if="data.subject.stale" class="text-[12px] font-medium text-amber-300">{{ tx("场景有更新") }}</p>
    <p v-else class="text-[12px] text-slate-300">{{ tx("场景 · {0} 个镜头", [data.count]) }}</p>
  </div>

  <div
    v-else :data-testid="`cv-subject-${data.subject.id}`"
    :class="['cv-node relative flex w-[210px] items-center gap-3 border-b border-emerald-300/40 pb-3 text-left', selected ? 'outline outline-1 outline-offset-[7px] outline-gold-500' : '']"
  >
    <div class="h-[74px] w-[74px] shrink-0 bg-gradient-to-b from-white to-neutral-200 p-1.5 shadow-lg">
      <img :src="productImageUrl(data.subject.id, data.subject.version)" :alt="data.subject.title" class="h-full w-full object-contain mix-blend-multiply" draggable="false" />
    </div>
    <div class="min-w-0">
      <p class="truncate font-serif text-[16px] leading-6 tracking-[0.04em] text-white" :title="data.subject.title">{{ data.subject.title }}</p>
      <p v-if="data.subject.stale" class="text-[12px] font-medium text-amber-300">{{ tx("道具有更新") }}</p>
      <p v-else class="text-[12px] text-slate-300">{{ tx("道具 · {0} 个镜头", [data.count]) }}</p>
    </div>
    <Handle type="source" :position="Position.Right" class="cv-handle-material" />
  </div>
</template>
