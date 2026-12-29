<script setup lang="ts">
import { tx, txServer } from "@/i18n";
// 并排对比：同一镜头的多个版本一起播放，挑一个用。
// 默认只看最近一批「出几版」的候选，可切到全部版本；数字键 1–4 直接选，空格同时播放 / 暂停。
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { latestBatch, type StudioShot } from "@/components/studio/studioTypes";

const props = defineProps<{
  shot: StudioShot;
  vertical: boolean;
  /** 只有正在审核的镜头能换版本 */
  canPick: boolean;
  submitting: boolean;
}>();

const emit = defineEmits<{
  (e: "pick", n: number): void;
  (e: "present", index: number, stage: "video", order: number[]): void;
  (e: "close"): void;
}>();

const batch = computed(() => latestBatch(props.shot));
const scope = ref<"batch" | "all">(batch.value.length ? "batch" : "all");
const shown = computed(() => (scope.value === "batch" && batch.value.length ? batch.value : props.shot.versions));
const playing = ref(true);
const metadata = (n: number) => props.shot.raw.versions?.find(v => v.n === n);
const ranking = computed(() => scope.value === "batch" ? props.shot.raw.take_ranking : null);
function frameLabel(n: number) {
  const version = metadata(n);
  if (version?.retries) return tx("已重试 · 独立首帧");
  if (version?.first_frame_source === "chain") return tx("接上一镜 v") + version.chained_from;
  const frame = version?.inputs?.first_frame;
  return frame?.startsWith("picked:") ? tx("复用手选首帧 ") + frame.slice(7) : tx("独立首帧");
}
const players = ref<HTMLVideoElement[]>([]);

function setPlayer(el: unknown, i: number): void {
  if (el) players.value[i] = el as HTMLVideoElement;
}

function syncAll(fromStart: boolean): void {
  const list = players.value.slice(0, shown.value.length).filter(Boolean);
  if (scope.value === "all" && props.shot.raw.take_budget_enabled) {
    list.forEach(v => v.pause());
    return;
  }
  for (const v of list) {
    if (fromStart) v.currentTime = 0;
    if (playing.value) void v.play().catch(() => undefined);
    else v.pause();
  }
}

function togglePlay(): void {
  playing.value = !playing.value;
  syncAll(false);
}

function restart(): void {
  playing.value = true;
  syncAll(true);
}

watch(
  () => props.shot.raw.selection_tracking && props.canPick
    ? [props.shot.index, ...shown.value.map(v => v.n)].join("/") : "",
  key => {
    if (key) emit("present", props.shot.index, "video", shown.value.map(v => v.n));
  },
  { immediate: true, flush: "post" },
);

watch(shown, async () => {
  players.value = [];
  await nextTick();
  syncAll(true);
});

function pick(n: number): void {
  if (!props.canPick || props.submitting || n === props.shot.currentVersion) return;
  emit("pick", n);
}

function onKey(e: KeyboardEvent): void {
  if (e.key === "Escape") {
    e.stopPropagation();
    emit("close");
  } else if (e.key === " ") {
    e.preventDefault();
    togglePlay();
  } else if (/^[1-9]$/.test(e.key)) {
    const v = shown.value[Number(e.key) - 1];
    if (v) pick(v.n);
  }
}

onMounted(() => {
  window.addEventListener("keydown", onKey, true);
  void nextTick(() => syncAll(true));
});
onUnmounted(() => window.removeEventListener("keydown", onKey, true));

const cols = computed(() => Math.min(4, Math.max(1, shown.value.length)));
</script>

<template>
  <div class="film absolute inset-0 z-30 bg-neutral-950/90 backdrop-blur-sm flex flex-col" data-testid="cv-compare" @click.self="emit('close')">
    <div class="shrink-0 flex flex-wrap items-center gap-2 px-3 py-3 text-white">
      <div class="text-sm font-semibold">{{ tx("镜头 {0} · 并排对比", [shot.no]) }}</div>
      <div class="flex rounded-sm bg-white/10 p-0.5 text-xs">
        <button
          v-if="batch.length"
          type="button"
          :class="['px-3 py-1 rounded-sm', scope === 'batch' ? 'bg-white text-neutral-900' : 'text-white/70']"
          data-testid="cv-compare-batch"
          @click="scope = 'batch'"
        >
          {{ tx("最新一批 · {0}", [batch.length]) }}
        </button>
        <button
          type="button"
          :class="['px-3 py-1 rounded-sm', scope === 'all' ? 'bg-white text-neutral-900' : 'text-white/70']"
          data-testid="cv-compare-all"
          @click="scope = 'all'"
        >
          {{ tx("全部版本 · {0}", [shot.versions.length]) }}
        </button>
      </div>
      <span v-if="scope === 'all' && shot.raw.take_budget_enabled" class="text-xs text-white/80">{{ tx("历史版本 · 单独播放，跨批不排名") }}</span>
      <template v-else>
      <button type="button" class="px-3 py-1 rounded-sm bg-white/10 hover:bg-white/20 text-xs" @click="togglePlay">{{ tx("{0}（空格）", [playing ? tx("暂停") : tx("播放")]) }}</button>
      <button type="button" class="px-3 py-1 rounded-sm bg-white/10 hover:bg-white/20 text-xs" @click="restart">{{ tx("一起从头") }}</button>
      </template>
      <span class="text-[11px] text-white/50 hidden md:inline">{{ canPick ? tx("点画面或按数字键挑一个") : tx("这个镜头不在审核中，只能看") }}</span>
      <button type="button" class="ml-auto w-8 h-8 rounded-full hover:bg-white/10 text-white" :title="tx('关闭（Esc）')" @click="emit('close')">✕</button>
    </div>

    <div v-if="shown.some(v => metadata(v.n)?.blind)" class="px-4 pb-2 text-white text-sm">{{ tx("盲选版本已隐藏评审分数和推荐，请按画面选择。") }}</div>
    <div v-else-if="ranking?.order" class="px-4 pb-2 text-white text-sm" data-testid="take-ranking">
      {{ ranking.recommended ? tx("同输入推荐 v") + ranking.recommended : ranking.tied?.length ? tx("并列，请人工选择") : tx("暂无有效推荐，请人工确认") }}
      <span v-if="ranking.order.length" class="text-xs ml-3">{{ tx("合格顺序 v{0}", [ranking.order.join(" › v")]) }}</span>
    </div>
    <div class="flex-1 min-h-0 overflow-auto px-3 pb-5 grid gap-3 items-center justify-center max-sm:!grid-cols-2" :style="{ gridTemplateColumns: `repeat(${cols}, minmax(0, ${vertical ? '300px' : '520px'}))` }">
      <div v-for="(v, i) in shown" :key="v.n" class="min-h-0 flex flex-col gap-2" :data-testid="`cv-compare-v${v.n}`">
        <button
          type="button"
          :disabled="!canPick || submitting"
          :class="[
            'relative rounded-2xl overflow-hidden bg-black border-2 transition-colors max-h-[calc(100vh-12rem)] mx-auto',
            vertical ? 'aspect-[9/16]' : 'aspect-video w-full',
            v.n === shot.currentVersion ? 'border-emerald-600' : 'border-transparent hover:border-white/60',
            canPick && !submitting ? 'cursor-pointer' : 'cursor-default',
          ]"
          @click="pick(v.n)"
        >
          <video :controls="scope === 'all' && shot.raw.take_budget_enabled" @click="scope === 'all' && shot.raw.take_budget_enabled && $event.stopPropagation()" :ref="(el) => setPlayer(el, i)" :src="v.url" class="w-full h-full object-contain" muted loop playsinline preload="auto" />
          <span class="absolute top-2 left-2 w-6 h-6 rounded-full film bg-black/60 text-white text-xs flex items-center justify-center">{{ i + 1 }}</span>
          <span v-if="v.n === shot.currentVersion" class="absolute top-2 right-2 px-2 py-0.5 rounded bg-emerald-600 text-white text-[11px]">{{ tx("当前") }}</span>
        </button>
        <div class="flex items-center gap-2 text-xs text-white/80">
          <button type="button" class="font-medium text-white underline" :disabled="!canPick || submitting" @click="pick(v.n)">{{ tx("选 v{0}", [v.n]) }}</button>
          <span class="truncate" :title="txServer(v.note)">{{ txServer(v.note) }}</span>
          <span v-if="v.costCny > 0" class="ml-auto shrink-0 text-white/50">¥{{ v.costCny.toFixed(2) }}</span>
        </div>
        <div v-if="metadata(v.n)?.evaluation" class="text-xs text-white/90 leading-relaxed">
          <p>{{ frameLabel(v.n) }}</p>
          <p>{{ txServer(metadata(v.n)?.evaluation?.reason ?? "") }} · {{ metadata(v.n)?.evaluation?.total ?? tx("待确认") }}</p>
          <p v-if="metadata(v.n)?.evaluation?.start != null">{{ tx("首 {0} · 中 {1} · 尾 {2}", [metadata(v.n)?.evaluation?.start, metadata(v.n)?.evaluation?.middle, metadata(v.n)?.evaluation?.end]) }}
            <span v-if="metadata(v.n)?.evaluation?.continuity != null"> {{ tx("· 接拍 {0}", [metadata(v.n)?.evaluation?.continuity]) }}</span></p>
          <p v-if="metadata(v.n)?.evaluation?.model === 'fixture'">{{ tx("模拟评审") }}</p>
        </div>
      </div>
    </div>
  </div>
</template>
