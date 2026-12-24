<script setup lang="ts">
import { tx } from "@/i18n";
// 分组：展开时是一圈金线框着几行镜头，收起后是一张带缩略图的卡片
import { computed } from "vue";
import { Handle, Position } from "@vue-flow/core";
import type { SectionNodeData } from "./canvasGraph";
import GroupName from "./GroupName.vue";

const props = defineProps<{ data: SectionNodeData; selected?: boolean }>();
const emit = defineEmits<{ (e: "toggle"): void; (e: "rename", name: string): void; (e: "remove"): void }>();
const seconds = computed(() => props.data.shots.reduce((a, s) => a + s.duration, 0));
const strip = computed(() => props.data.shots.slice(0, 6));
</script>

<template>
  <div
    :class="['cv-node relative border text-slate-200', selected ? 'border-gold-300' : 'border-gold-500/60', data.group.collapsed ? 'bg-neutral-950/85 shadow-lg' : 'bg-gold-300/[0.04]']"
    :style="{ width: `${data.width}px`, height: `${data.height}px` }" :data-testid="`cv-group-${data.group.id}`"
  >
    <header class="cv-section-head pointer-events-auto flex h-[60px] items-center gap-4 px-6">
      <GroupName class="font-serif text-[26px] text-white" :name="data.group.name" @rename="emit('rename', $event)" />
      <span class="shrink-0 text-[13px] text-slate-300">{{ tx("{0} 个镜头 · {1} 秒", [data.shots.length, seconds]) }}</span>
      <button type="button" class="nodrag ml-auto shrink-0 border border-gold-500/70 px-3 py-1 text-[13px] text-gold-200 hover:bg-gold-500 hover:text-neutral-900" :aria-expanded="!data.group.collapsed" data-testid="cv-group-toggle" @click.stop="emit('toggle')">{{ data.group.collapsed ? tx("展开镜头") : tx("收起") }}</button>
      <button type="button" class="nodrag shrink-0 text-[13px] text-slate-300 hover:text-white" :title="tx('只去掉分组，镜头不变')" @click.stop="emit('remove')">{{ tx("解散") }}</button>
    </header>
    <div v-if="data.group.collapsed" class="pointer-events-auto flex gap-2 px-6">
      <div v-for="s in strip" :key="s.index" class="relative h-[104px] w-[60px] overflow-hidden bg-neutral-800">
        <video v-if="s.thumbUrl" :src="s.thumbUrl" class="h-full w-full object-cover" muted preload="metadata" />
        <span class="absolute bottom-0.5 left-1 font-serif text-sm text-white">{{ s.no }}</span>
      </div>
      <span v-if="data.shots.length > strip.length" class="self-center text-[13px]">+{{ data.shots.length - strip.length }}</span>
    </div>
    <template v-if="data.group.collapsed">
      <Handle v-if="data.assetTarget" id="asset" type="target" :position="Position.Top" />
      <Handle type="target" :position="Position.Left" />
      <Handle type="source" :position="Position.Right" />
    </template>
  </div>
</template>
