<script setup lang="ts">
// 画布底部面板（选中首帧节点时）：先出几张首帧并排挑，挑好再拍视频。
// 图比视频便宜得多：先把画面挑对，是最省钱的画质提升。
import { computed, ref, watch } from "vue";
import { buildAuthorizedAssetUrl } from "@/api/webApi";
import type { StudioShot } from "@/components/studio/studioTypes";

const props = defineProps<{
  shot: StudioShot;
  submitting: boolean;
  /** 这一镜是不是排在后面、可能接上一镜结尾拍：挑了图就不接了 */
  afterFirst: boolean;
}>();

const emit = defineEmits<{
  (e: "make", n: number, note: string): void;
  (e: "pick", n: number): void;
  (e: "close"): void;
}>();

const COUNTS = [1, 2, 3, 4] as const;
const count = ref(4);
const note = ref("");
const confirming = ref(false);

watch(
  () => props.shot.index,
  () => {
    note.value = "";
    confirming.value = false;
  },
);

const options = computed(() => props.shot.raw.frame_options ?? []);
const picked = computed(() => props.shot.raw.frame_pick ?? 0);
const pickable = computed(() => !!props.shot.raw.frame_pickable);
const unit = computed(() => props.shot.raw.frame_unit_cost_cny ?? 0);
const cost = computed(() => unit.value * count.value);
/** 自动打分最高的那张（仅供参考） */
const bestN = computed(() => {
  let best: { n: number; score: number } | null = null;
  for (const o of options.value) {
    if (o.score == null || o.artifact) continue;
    if (!best || o.score > best.score) best = { n: o.n, score: o.score };
  }
  return best?.n ?? 0;
});

function make(): void {
  if (!confirming.value) {
    confirming.value = true;
    return;
  }
  confirming.value = false;
  emit("make", count.value, note.value.trim());
  note.value = "";
}
</script>

<template>
  <div
    class="pointer-events-auto w-full max-w-[680px] max-h-[60vh] overflow-y-auto rounded-2xl bg-white/95 backdrop-blur border border-black/10 shadow-[0_12px_40px_rgba(0,0,0,0.12)] p-3.5 space-y-2.5"
    data-testid="cv-frame-panel"
    @keydown.stop
  >
    <div class="flex items-center gap-2 text-xs text-neutral-500">
      <span class="text-sm font-semibold text-neutral-800">镜头 {{ shot.no }} · 首帧</span>
      <span v-if="picked">用第 {{ picked }} 张拍</span>
      <span v-else>自动出图</span>
      <button type="button" class="ml-auto w-6 h-6 rounded-full hover:bg-black/5" title="关闭" @click="emit('close')">✕</button>
    </div>

    <p class="text-[12px] text-neutral-500 leading-relaxed">
      先出几张图挑一张，再拍视频：一张图约 ¥{{ unit.toFixed(2) }}，比重拍视频便宜得多。
      <template v-if="afterFirst">挑了图，这一镜就不接上一镜的结尾画面，衔接处改为转场。</template>
    </p>

    <div v-if="options.length" class="grid grid-cols-4 gap-2" data-testid="cv-frame-options">
      <button
        v-for="o in options"
        :key="o.n"
        type="button"
        :disabled="submitting || !pickable"
        :class="[
          'relative rounded-lg overflow-hidden border-2 text-left disabled:cursor-default',
          o.n === picked ? 'border-[#0b57d0] ring-2 ring-[#0b57d0]/20' : 'border-transparent hover:border-black/20',
        ]"
        :title="o.note ? `补充：${o.note}` : ''"
        :data-testid="`cv-frame-option-${o.n}`"
        @click="emit('pick', o.n === picked ? 0 : o.n)"
      >
        <img :src="buildAuthorizedAssetUrl(o.url)" alt="" class="w-full aspect-square object-cover block" draggable="false" />
        <span class="absolute left-1 top-1 px-1.5 rounded-full bg-black/55 text-white text-[10px]">#{{ o.n }}</span>
        <span v-if="o.n === picked" class="absolute right-1 top-1 px-1.5 rounded-full bg-[#0b57d0] text-white text-[10px]">已挑</span>
        <span v-else-if="o.n === bestN" class="absolute right-1 top-1 px-1.5 rounded-full bg-emerald-600 text-white text-[10px]" title="自动打分最高，仅供参考">推荐</span>
        <span v-if="o.artifact" class="absolute left-1 bottom-1 px-1.5 rounded-full bg-rose-600 text-white text-[10px]">疑似有字</span>
      </button>
    </div>
    <div v-if="options.length && pickable" class="text-[11px] text-neutral-400">
      点一张就用它拍；再点一次取消，回到自动出图。挑选不花钱。
    </div>

    <div v-if="pickable" class="flex flex-wrap items-center gap-2">
      <input
        v-model="note"
        type="text"
        maxlength="300"
        placeholder="补充画面要求（可不填），比如：暖色、近景、商品放正中"
        class="flex-1 min-w-[200px] rounded-full border border-black/10 px-3 py-1.5 text-xs outline-none focus:border-[#0b57d0]"
        data-testid="cv-frame-note"
      />
      <div class="flex items-center rounded-full bg-neutral-100 p-0.5 text-xs">
        <button
          v-for="c in COUNTS"
          :key="c"
          type="button"
          :class="['px-2.5 py-1 rounded-full', c === count ? 'bg-white shadow-sm text-neutral-900' : 'text-neutral-500']"
          @click="count = c; confirming = false"
        >{{ c }} 张</button>
      </div>
      <button
        type="button"
        :disabled="submitting"
        :class="['px-3 py-1.5 rounded-full text-xs text-white disabled:opacity-40', confirming ? 'bg-orange-500' : 'bg-[#0b57d0]']"
        data-testid="cv-frame-make"
        @click="make"
      >{{ confirming ? `确认出 ${count} 张 · 约 ¥${cost.toFixed(2)}` : `${options.length ? "再出" : "出"} ${count} 张 · 约 ¥${cost.toFixed(2)}` }}</button>
      <button v-if="confirming" type="button" class="px-2 py-1.5 rounded-full text-xs text-neutral-600 hover:bg-black/5" @click="confirming = false">取消</button>
    </div>
    <div v-else class="text-[11px] text-neutral-400">这一镜已经通过，要换画面请选中它的视频节点重拍。</div>
  </div>
</template>
