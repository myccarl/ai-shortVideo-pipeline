<script setup lang="ts">
// 画布节点：某个镜头的一个视频版本；没生成时是占位
import { Handle, Position } from "@vue-flow/core";
import { formatClipStatus } from "@/types/web";
import { pauseOnLeave, playOnHover } from "@/components/studio/studioTypes";
import type { VideoNodeData } from "./canvasGraph";

defineProps<{ data: VideoNodeData; selected?: boolean }>();
</script>

<template>
  <div
    :class="['cv-node', data.vertical ? 'w-[160px]' : 'w-[240px]']"
    :data-testid="data.version ? `cv-video-${data.shot.index}-${data.version.n}` : `cv-video-${data.shot.index}-pending`"
  >
    <div class="flex items-center gap-1 text-[11px] text-neutral-500 mb-1 min-w-0">
      <span class="shrink-0">▶ 镜头 {{ data.shot.no }}</span>
      <template v-if="data.version">
        <span class="shrink-0 font-medium text-neutral-700">v{{ data.version.n }}</span>
        <span v-if="data.version.batch" class="shrink-0 px-1 rounded bg-violet-100 text-violet-700 text-[10px]">候选</span>
        <span class="truncate" :title="data.version.note">{{ data.version.note }}</span>
      </template>
    </div>
    <div
      :class="[
        'relative rounded-xl overflow-hidden border',
        data.vertical ? 'aspect-[9/16]' : 'aspect-video',
        data.version ? 'bg-black' : 'bg-neutral-50 border-dashed',
        selected ? 'border-[#0b57d0] ring-2 ring-[#0b57d0]/25' : data.isCurrent && data.version ? 'border-emerald-500' : 'border-black/10',
      ]"
    >
      <video
        v-if="data.version"
        :src="data.version.url"
        class="w-full h-full object-cover"
        muted
        loop
        playsinline
        preload="metadata"
        @mouseenter="playOnHover"
        @mouseleave="pauseOnLeave"
      />
      <div v-else class="absolute inset-0 flex flex-col items-center justify-center gap-2 text-xs text-neutral-400">
        <div v-if="data.shot.status === 'in_progress'" class="w-6 h-6 rounded-full border-2 border-neutral-200 border-t-[#0b57d0] animate-spin" />
        {{ formatClipStatus(data.shot.status) }}
      </div>
      <span v-if="data.version && data.isCurrent" class="absolute top-1.5 left-1.5 px-1.5 py-0.5 rounded bg-emerald-600 text-white text-[10px]">
        {{ data.shot.status === "locked" ? "已锁定" : "当前" }}
      </span>
      <span v-if="data.version && data.version.costCny > 0" class="absolute bottom-1.5 right-1.5 px-1.5 py-0.5 rounded bg-black/55 text-white text-[10px]">¥{{ data.version.costCny.toFixed(2) }}</span>
    </div>
    <Handle type="target" :position="Position.Left" />
    <Handle type="source" :position="Position.Right" />
  </div>
</template>
