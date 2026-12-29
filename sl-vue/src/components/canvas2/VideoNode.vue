<script setup lang="ts">
import { tx, txServer } from "@/i18n";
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
    <div class="flex items-center gap-1 text-[11px] text-slate-300 mb-1.5 min-w-0">
      <span v-if="!data.version" class="shrink-0">{{ tx("视频") }}</span>
      <template v-if="data.version">
        <span class="shrink-0 font-serif text-[15px] text-white">{{ tx("第 {0} 版", [data.version.n]) }}</span>
        <span v-if="data.version.tier" :class="['shrink-0 border px-1 text-[10px]', data.version.tier === 'final' ? 'border-gold-300 text-gold-200' : 'border-slate-500 text-slate-300']" :data-testid="`cv-tier-${data.version.tier}`">{{ data.version.tier === "final" ? tx("正片") : tx("样片") }}</span>
        <span v-if="data.version.batch" class="shrink-0 px-1 rounded bg-blush-100 text-blush-700 text-[10px]">{{ tx("候选") }}</span>
        <span class="truncate" :title="txServer(data.version.note)">{{ txServer(data.version.note) }}</span>
      </template>
    </div>
    <div
      :class="[
        'relative overflow-hidden border',
        data.vertical ? 'aspect-[9/16]' : 'aspect-video',
        data.version ? 'bg-neutral-900' : 'bg-white/[0.06] border-dashed',
        data.version ? 'border-transparent' : 'border-slate-500',
        data.isCurrent && data.version ? 'shadow-xl' : '',
        selected ? 'outline outline-1 outline-offset-[5px] outline-gold-500' : '',
        data.version && !data.isCurrent && !selected ? 'opacity-60 hover:opacity-100' : '',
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
      <div v-else class="absolute inset-0 flex flex-col items-center justify-center gap-2 text-xs text-slate-300">
        <span v-if="data.shot.status === 'in_progress'" class="cv-developing" />
        <div v-if="data.shot.status === 'in_progress'" class="w-6 h-6 rounded-full border-2 border-white/20 border-t-gold-300 animate-spin" />
        {{ formatClipStatus(data.shot.status) }}
      </div>
      <!-- 通过的版本标为定稿 -->
      <span v-if="data.version && data.isCurrent && data.shot.status === 'locked'" class="absolute left-0 top-3 bg-gold-300 px-2.5 py-1 font-serif text-[12px] tracking-[0.2em] text-neutral-950" :title="tx('已锁定')">{{ tx("定稿") }}</span>
      <span v-else-if="data.version && data.isCurrent" class="absolute left-2 top-2 rounded-sm bg-white/90 px-1.5 py-0.5 text-[11px] text-neutral-900">{{ tx("当前") }}</span>
      <span v-if="data.version && data.version.costCny > 0" class="absolute bottom-1.5 right-1.5 px-1.5 py-0.5 rounded film bg-black/55 text-white text-[10px]">¥{{ data.version.costCny.toFixed(2) }}</span>
    </div>
    <Handle type="target" :position="Position.Left" />
    <Handle type="source" :position="Position.Right" />
  </div>
</template>
