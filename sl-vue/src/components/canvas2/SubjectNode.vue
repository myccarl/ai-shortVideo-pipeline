<script setup lang="ts">
import { tx } from "@/i18n";
// 画布节点：商品，像专柜里单独打光的一件陈列
import { Handle, Position } from "@vue-flow/core";
import { productImageUrl } from "@/api/webApi";
import type { SubjectNodeData } from "./canvasGraph";

defineProps<{ data: SubjectNodeData; selected?: boolean }>();
</script>

<template>
  <div class="cv-node w-[210px] text-center" :data-testid="`cv-subject-${data.subject.id}`">
    <div :class="['relative bg-gradient-to-b from-white to-neutral-100 p-4 shadow-lg', selected ? 'outline outline-1 outline-offset-[5px] outline-gold-500' : '']">
      <img :src="productImageUrl(data.subject.id, data.subject.latest_version)" :alt="data.subject.title" class="h-[118px] w-full object-contain mix-blend-multiply" draggable="false" />
      <Handle type="source" :position="Position.Right" class="cv-handle-product" />
    </div>
    <p class="mt-3 truncate font-serif text-[17px] leading-6 tracking-[0.06em] text-white" :title="data.subject.title">{{ data.subject.title }}</p>
    <p v-if="data.subject.stale" class="text-[12px] font-medium text-amber-300">{{ tx("商品有更新") }}</p>
    <p v-else class="text-[12px] text-slate-300">{{ tx("商品 · {0} 个镜头在用", [data.count]) }}</p>
  </div>
</template>
