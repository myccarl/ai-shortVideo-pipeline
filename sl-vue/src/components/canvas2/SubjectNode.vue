<script setup lang="ts">
import { Handle, Position } from "@vue-flow/core";
import { productImageUrl } from "@/api/webApi";
import type { SubjectNodeData } from "./canvasGraph";

defineProps<{ data: SubjectNodeData; selected?: boolean }>();
</script>

<template>
  <div class="cv-node w-[210px]" :data-testid="`cv-subject-${data.subject.id}`">
    <div class="mb-1.5 flex items-center justify-between text-[11px] text-neutral-500">
      <span>商品</span>
      <span v-if="data.subject.stale" class="rounded-full bg-amber-100 px-2 py-0.5 text-amber-800">商品有更新</span>
    </div>
    <div :class="['rounded-2xl overflow-hidden border bg-white', selected ? 'ring-2 ring-blue-100 border-[#0b57d0]' : 'border-black/10']">
      <img :src="productImageUrl(data.subject.id, data.subject.latest_version)" :alt="data.subject.title" class="h-[126px] w-full bg-neutral-50 object-contain" draggable="false" />
      <div class="p-3">
        <p class="truncate text-[13px] font-semibold" :title="data.subject.title">{{ data.subject.title }}</p>
        <p class="mt-1 text-[11px] text-neutral-500">{{ data.count }} 个镜头在用</p>
      </div>
    </div>
    <Handle type="source" :position="Position.Right" />
  </div>
</template>
