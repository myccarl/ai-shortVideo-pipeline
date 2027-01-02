<script setup lang="ts">
import { tx } from "@/i18n";
// W2 工作台左栏：成片 + 镜头缩略图网格，悬停即播
import { CLIP_STATUS_LABELS, type ClipStatus } from "@/types/web";
import { pauseOnLeave, playOnHover, type StudioSelection, type StudioShot } from "./studioTypes";

defineProps<{
  landscape?: boolean;
  title: string;
  shots: StudioShot[];
  selected: StudioSelection;
  finalUrl: string;
  totalDuration: number;
  totalCost: number;
}>();

const emit = defineEmits<{ (e: "select", v: StudioSelection): void }>();

function dotClass(status: string): string {
  if (status === "locked" || status === "done") return "bg-emerald-500";
  if (status === "waiting_review" || status === "generated") return "bg-amber-400";
  if (status === "in_progress" || status === "dirty") return "bg-sky-500 animate-pulse";
  if (status === "failed" || status === "cancelled") return "bg-rose-500";
  return "bg-neutral-300";
}
</script>

<template>
  <aside class="border-r border-black/[0.07] flex flex-col min-h-0 bg-white" data-testid="studio-shot-rail">
    <div class="px-4 pt-4 pb-3">
      <div class="font-serif text-[15px] truncate" :title="title">{{ title }}</div>
      <div class="text-[11px] mt-0.5 text-neutral-500">
        {{ tx("{0} 个镜头 · {1}s", [shots.length, totalDuration]) }}<span v-if="totalCost > 0"> · ≈ ¥{{ totalCost.toFixed(2) }}</span>
      </div>
    </div>

    <div class="flex-1 overflow-y-auto px-3 pb-3 pt-1 gap-2" :class="landscape ? 'flex flex-col [&>button]:shrink-0' : 'grid grid-cols-2 content-start'">
      <button
        v-if="finalUrl"
        type="button"
        :class="['col-span-2 relative rounded-xl overflow-hidden aspect-video bg-black', selected === 'final' ? 'ring-[3px] ring-gold-300 ring-offset-2 ring-offset-white' : '']"
        @click="emit('select', 'final')"
      >
        <video :src="finalUrl" muted loop playsinline preload="metadata" class="w-full h-full object-cover" @mouseenter="playOnHover" @mouseleave="pauseOnLeave" />
        <span class="absolute left-2 top-2 px-2 py-0.5 rounded-sm film bg-black/60 text-white text-[10px]">{{ tx("成片 {0}s", [totalDuration]) }}</span>
      </button>

      <button
        v-for="s in shots"
        :key="s.index"
        type="button"
        :title="tx('镜头 {0} · {1}', [s.no, CLIP_STATUS_LABELS[s.status as ClipStatus] ?? s.status])"
        :class="['relative rounded-xl overflow-hidden text-left', landscape ? 'col-span-2 aspect-video' : 'aspect-[9/16]', s.thumbUrl ? 'bg-black' : 'bg-neutral-100 border border-dashed border-neutral-300', selected === s.index ? 'ring-[3px] ring-gold-300 ring-offset-2 ring-offset-white' : '']"
        @click="emit('select', s.index)"
      >
        <video v-if="s.thumbUrl" :src="s.thumbUrl" muted loop playsinline preload="metadata" class="w-full h-full object-cover" @mouseenter="playOnHover" @mouseleave="pauseOnLeave" />
        <div v-else class="absolute inset-0 p-2 pt-7 text-[10px] leading-snug text-neutral-500 line-clamp-6">{{ s.scene || s.narration }}</div>
        <span class="absolute left-1.5 top-1.5 px-1.5 py-0.5 rounded-sm film bg-black/60 text-white text-[10px]">#{{ s.no }} · {{ tx("{0} 秒", [s.duration]) }}</span>
        <span v-if="s.versions.length > 1" class="absolute right-1.5 top-1.5 px-1.5 rounded film bg-black/60 text-white text-[10px]">⧉{{ s.versions.length }}</span>
        <span :class="['absolute left-1.5 bottom-1.5 w-2 h-2 rounded-full ring-2 ring-white', dotClass(s.status)]" />
      </button>

      <div v-if="!shots.length" class="col-span-2 text-xs text-neutral-400 py-8 text-center leading-relaxed">
        {{ tx("选定方案后，") }}<br />{{ tx("镜头会出现在这里") }}
      </div>
    </div>
  </aside>
</template>
