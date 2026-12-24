<script setup lang="ts">
import { tx, txServer } from "@/i18n";
// 重拍片段：在胶片上框出几秒，只重拍这几秒，其余画面、时长和声音原样保留。
import axios from "axios";
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { extractApiError, fetchPartPlan, reshootPart } from "@/api/webApi";
import type { StudioShot } from "@/components/studio/studioTypes";
import { useWebProjectStore } from "@/stores/webProjectStore";
import type { PartPlan } from "@/types/web";

const props = defineProps<{
  projectId: string;
  shot: StudioShot;
  versionN: number | null;
  vertical: boolean;
}>();
const emit = defineEmits<{ (e: "close"): void }>();
const store = useWebProjectStore();

const versionN = ref(props.versionN ?? props.shot.currentVersion);
const version = computed(() => props.shot.versions.find((v) => v.n === versionN.value) ?? null);
/** 样片画质不够，不能拿来补 */
const usable = computed(() => props.shot.versions.filter((v) => v.tier !== "draft"));

const plan = ref<PartPlan | null>(null);
const start = ref(0);
const length = ref(0);
const loading = ref(false);
const warning = ref("");
const note = ref("");
const HINTS = [tx("动作慢一点"), tx("手部动作自然一些"), tx("镜头稳一点，不要晃"), tx("去掉多余的动作")];

const total = computed(() => plan.value?.duration_sec ?? 0);
const latest = computed(() => Math.max(0, total.value - length.value));
const end = computed(() => Math.min(total.value, start.value + length.value));
const lengths = computed(() => [...new Set([...(plan.value?.tail_lengths ?? []), ...(plan.value?.middle_lengths ?? [])])].sort((a, b) => a - b));
/** 这个长度能放在镜头中间；不能的话只能一直拍到结尾 */
const movable = computed(() => !!plan.value?.middle_lengths.includes(length.value));
const pct = (t: number): string => (total.value ? `${(t / total.value) * 100}%` : "0%");
const sec = (t: number): string => t.toFixed(1);

// ── 报价：框一动就重新问，以最后一次为准 ──
let request = 0;
let timer: ReturnType<typeof setTimeout> | undefined;
async function load(window?: { start: number; length: number }): Promise<void> {
  const seq = ++request;
  loading.value = true;
  try {
    const next = await fetchPartPlan(props.projectId, props.shot.index, { version: versionN.value, ...window });
    if (seq !== request) return;
    plan.value = next;
    start.value = next.start_sec;
    length.value = next.length_sec;
  } catch (err) {
    if (seq !== request) return;
    warning.value = extractApiError(err, tx("暂时没能获取价格，请重试"));
    if (!window) plan.value = null;
  } finally {
    if (seq === request) loading.value = false;
  }
}
function requote(): void {
  request += 1; // 正在路上的旧报价作废
  loading.value = true;
  warning.value = "";
  clearTimeout(timer);
  timer = setTimeout(() => void load({ start: start.value, length: length.value }), 220);
}
function moveTo(t: number): void {
  if (store.submitting) return;
  const next = movable.value ? Math.min(Math.max(0, t), latest.value) : latest.value;
  if (Math.abs(next - start.value) < 0.001) return;
  start.value = next;
  seek(next);
  requote();
}
function setLength(n: number): void {
  if (n === length.value || store.submitting) return;
  length.value = n;
  start.value = movable.value ? Math.min(start.value, latest.value) : latest.value;
  seek(start.value);
  requote();
}
watch(versionN, () => {
  plan.value = null;
  warning.value = "";
  void load();
});

// ── 拖动金框 ──
const track = ref<HTMLElement | null>(null);
const dragging = ref(false);
let grip = 0;
const timeAt = (e: PointerEvent): number => {
  const box = track.value!.getBoundingClientRect();
  return box.width ? ((e.clientX - box.left) / box.width) * total.value : 0;
};
function onDown(e: PointerEvent): void {
  if (!movable.value || store.submitting) return;
  const t = timeAt(e);
  // 点在框外：把框的中心挪过来
  grip = t >= start.value && t <= end.value ? t - start.value : length.value / 2;
  dragging.value = true;
  track.value!.setPointerCapture?.(e.pointerId);
  moveTo(t - grip);
}
function onMove(e: PointerEvent): void {
  if (dragging.value) moveTo(timeAt(e) - grip);
}
function nudge(e: KeyboardEvent): void {
  const by = { ArrowLeft: -0.1, ArrowRight: 0.1 }[e.key];
  if (!by) return;
  e.preventDefault();
  moveTo(start.value + by);
}

// ── 视频：循环播放框住的几秒 ──
const video = ref<HTMLVideoElement | null>(null);
const time = ref(0);
const playing = ref(false);
let raf = 0;
function seek(t: number): void {
  const el = video.value;
  if (!el) return;
  el.pause();
  el.currentTime = time.value = t;
}
/** 放到框的右边就回到左边 */
function keepInside(): void {
  const el = video.value;
  if (!el || el.paused || el.seeking) return;
  if (el.currentTime >= end.value - 0.03 || el.currentTime < start.value - 0.1) el.currentTime = start.value;
  time.value = el.currentTime;
}
function follow(): void {
  if (!video.value || video.value.paused) return;
  keepInside();
  raf = requestAnimationFrame(follow);
}
function togglePlay(): void {
  const el = video.value;
  if (!el) return;
  if (!el.paused) return el.pause();
  el.currentTime = start.value;
  void el.play()?.catch(() => undefined);
}
function onPlay(): void {
  playing.value = true;
  cancelAnimationFrame(raf);
  raf = requestAnimationFrame(follow);
}
function onEnded(): void {
  togglePlay(); // 框到了结尾：接着循环
}

// ── 胶片：另开一个看不见的视频，一格一格画出来 ──
const CELLS = computed(() => (props.vertical ? 14 : 8));
const strip = ref<HTMLCanvasElement[]>([]);
const reel = ref<HTMLVideoElement | null>(null);
let cell = 0;
function startReel(): void {
  cell = 0;
  stepReel();
}
function stepReel(): void {
  const el = reel.value;
  if (el && cell < CELLS.value && Number.isFinite(el.duration)) el.currentTime = ((cell + 0.5) / CELLS.value) * el.duration;
}
function drawCell(): void {
  const el = reel.value;
  const canvas = strip.value[cell];
  if (!el || !canvas) return;
  canvas.width = props.vertical ? 90 : 160;
  canvas.height = props.vertical ? 160 : 90;
  canvas.getContext("2d")?.drawImage(el, 0, 0, canvas.width, canvas.height);
  cell += 1;
  stepReel();
}

async function confirm(): Promise<void> {
  const text = note.value.trim();
  if (!plan.value || !text || loading.value || store.submitting) return;
  store.submitting = true;
  store.clearFeedback();
  warning.value = "";
  const { plan_id, version: n, start_sec, length_sec } = plan.value;
  try {
    await reshootPart(props.projectId, props.shot.index, { plan_id, version: n, start_sec, length_sec, note: text });
    if (store.currentProject?.id === props.projectId) {
      store.currentProject.status = "generating";
      store.progressMessage = tx("正在重拍片段…");
    }
    emit("close");
  } catch (err) {
    warning.value = extractApiError(err, tx("没能开始，请稍后重试"));
    if (axios.isAxiosError(err) && err.response?.status === 409) {
      warning.value = tx("情况有变化，请重新确认价格");
      await load({ start: start_sec, length: length_sec });
    }
  } finally {
    store.submitting = false;
  }
}

function onKey(e: KeyboardEvent): void {
  if (e.key === "Escape") {
    e.stopPropagation();
    emit("close");
    return;
  }
  const tag = (e.target as HTMLElement | null)?.tagName;
  if (e.key !== " " || tag === "TEXTAREA" || tag === "BUTTON") return;
  e.preventDefault();
  e.stopPropagation();
  togglePlay();
}
onMounted(() => {
  window.addEventListener("keydown", onKey, true);
  void load();
});
onUnmounted(() => {
  window.removeEventListener("keydown", onKey, true);
  clearTimeout(timer);
  cancelAnimationFrame(raf);
  request += 1;
});
</script>

<template>
  <section class="satin-navy absolute inset-0 z-30 flex flex-col overflow-y-auto text-slate-200 md:overflow-hidden" role="dialog" :aria-label="tx('重拍片段')" data-testid="cv-part-studio">
    <header class="flex shrink-0 items-baseline gap-4 px-5 pb-3 pt-5 md:px-10 md:pt-7">
      <h2 class="shrink-0 font-serif text-3xl tracking-wide text-white">{{ tx("重拍片段") }}</h2>
      <p class="hidden text-[13px] text-slate-300 sm:block">{{ tx("只重拍框住的几秒，其余画面和声音原样保留。") }}</p>
      <button type="button" class="ml-auto h-8 w-8 self-center rounded-full text-white hover:bg-white/10" :aria-label="tx('关闭（Esc）')" @click="emit('close')">✕</button>
    </header>

    <div class="flex min-h-0 flex-1 flex-col gap-6 px-5 pb-6 md:flex-row md:gap-10 md:px-10">
      <div class="flex min-w-0 flex-1 flex-col items-center gap-5 md:min-h-0">
        <div :class="['cv-stage w-full shrink-0 md:h-auto md:min-h-0 md:flex-1', vertical ? 'h-[42vh]' : 'h-[56vw]']">
          <div class="relative overflow-hidden border border-gold-500/70 bg-neutral-950" :style="{ aspectRatio: vertical ? '9 / 16' : '16 / 9', width: `min(100cqw, 100cqh * ${vertical ? 9 / 16 : 16 / 9})` }">
            <video
              v-if="version" ref="video" :key="version.url" :src="version.url" class="h-full w-full object-contain" muted playsinline preload="auto"
              @loadeddata="seek(start)" @play="onPlay" @timeupdate="keepInside" @pause="playing = false" @ended="onEnded" @click="togglePlay"
            />
          </div>
        </div>

        <!-- 胶片 -->
        <div v-if="plan" class="w-full max-w-[760px] shrink-0 select-none">
          <div
            ref="track" :class="['relative flex h-16 touch-none bg-neutral-950', movable ? 'cursor-grab active:cursor-grabbing' : '']" data-testid="cv-part-track"
            @pointerdown="onDown" @pointermove="onMove" @pointerup="dragging = false" @pointercancel="dragging = false"
          >
            <video v-if="version" ref="reel" :key="version.url" :src="version.url" class="hidden" muted playsinline preload="auto" @loadeddata="startReel" @seeked="drawCell" />
            <canvas v-for="i in CELLS" :key="i" ref="strip" class="h-full min-w-0 flex-1 object-cover" aria-hidden="true" />
            <span class="pointer-events-none absolute inset-y-0 left-0 bg-[#0b1430]/75" :style="{ width: pct(start) }" />
            <span class="pointer-events-none absolute inset-y-0 right-0 bg-[#0b1430]/75" :style="{ width: pct(total - end) }" />
            <span
              role="slider" tabindex="0" :aria-label="tx('重拍的位置')" :aria-valuemin="0" :aria-valuemax="Number(latest.toFixed(1))" :aria-valuenow="Number(start.toFixed(1))"
              :aria-valuetext="tx('第 {0}–{1} 秒', [sec(start), sec(end)])" :aria-disabled="!movable" data-testid="cv-part-window"
              :class="['absolute -inset-y-1.5 border-x-[3px] border-y border-gold-300 focus:outline-none focus-visible:outline focus-visible:outline-1 focus-visible:outline-offset-4 focus-visible:outline-gold-200', dragging ? '' : 'transition-[left,width] duration-300']"
              :style="{ left: pct(start), width: pct(length) }" @keydown="nudge"
            />
            <span v-if="playing" class="pointer-events-none absolute -inset-y-1.5 w-px bg-white" :style="{ left: pct(time) }" />
          </div>
          <div class="mt-4 flex flex-wrap items-center justify-center gap-x-6 gap-y-3 text-[13px]">
            <span class="font-serif text-lg tabular-nums text-gold-200" data-testid="cv-part-range">{{ tx("第 {0}–{1} 秒", [sec(start), sec(end)]) }}</span>
            <button type="button" class="h-9 px-2 hover:text-white" @click="togglePlay">{{ playing ? tx("暂停") : tx("播放这一段") }}</button>
          </div>
        </div>
      </div>

      <aside class="flex shrink-0 flex-col gap-6 text-[13px] md:w-[340px] md:overflow-y-auto">
        <p v-if="warning" role="alert" class="border-l-2 border-rose-400 pl-3 leading-6 text-rose-200" data-testid="cv-part-warning">{{ txServer(warning) }}</p>
        <div v-if="usable.length > 1">
          <p class="mb-2 text-slate-300">{{ tx("在哪一版上改") }}</p>
          <div class="flex flex-wrap gap-2">
            <button
              v-for="v in usable" :key="v.n" type="button" :aria-pressed="v.n === versionN" :disabled="store.submitting"
              :class="['border px-3 py-1', v.n === versionN ? 'border-gold-300 text-gold-200' : 'border-white/20 hover:border-white/50']" @click="versionN = v.n"
            >v{{ v.n }}</button>
          </div>
        </div>
        <p v-if="!plan && loading" role="status">{{ tx("正在核对价格…") }}</p>

        <template v-if="plan">
          <div>
            <p class="mb-2 text-slate-300">{{ tx("重拍多长") }}</p>
            <div class="flex flex-wrap gap-2">
              <button
                v-for="n in lengths" :key="n" type="button" :aria-pressed="n === length" :data-testid="`cv-part-length-${n}`"
                :class="['border px-3 py-1', n === length ? 'border-gold-300 text-gold-200' : 'border-white/20 hover:border-white/50']" @click="setLength(n)"
              >{{ tx("{0} 秒", [n]) }}</button>
            </div>
            <p class="mt-3 leading-6 text-slate-300" data-testid="cv-part-place">{{ movable
              ? tx("拖动金框选位置，也可以用左右方向键微调。")
              : tx("这个长度只能拍到镜头结尾：当前的视频模型不能指定停在哪个画面。") }}</p>
          </div>

          <div class="space-y-3 border-t border-white/15 pt-5">
            <label class="block font-serif text-lg text-white" for="cv-part-note">{{ tx("这几秒想怎么拍？") }}</label>
            <textarea
              id="cv-part-note" v-model="note" rows="3" maxlength="300" :placeholder="tx('比如：手把杯子稳稳放下，不要抖')"
              class="w-full resize-none border border-white/20 bg-white/5 px-3 py-2 text-white placeholder:text-slate-400 focus:border-gold-300 focus:outline-none" data-testid="cv-part-note"
            />
            <div class="flex flex-wrap gap-x-4 gap-y-1.5 text-xs">
              <button v-for="h in HINTS" :key="h" type="button" class="border-b border-white/20 pb-0.5 hover:border-gold-300 hover:text-white" @click="note = note ? note + tx('，') + h : h">{{ h }}</button>
            </div>
          </div>

          <div class="space-y-3 md:mt-auto">
            <p class="leading-6 text-slate-300" data-testid="cv-part-model">
              {{ plan.other_model ? tx("中间的片段由 {0} 来拍，它能对上前后两个画面，质感可能略有差别。", [txServer(plan.provider_label)]) : tx("由 {0} 来拍。", [txServer(plan.provider_label)]) }}
              {{ plan.to_end ? tx("结尾画面会变，如果下一镜是接着它拍的，换上后要重新接一次。") : "" }}
            </p>
            <button
              type="button" class="sheen w-full bg-gold-300 py-3 text-neutral-950 disabled:opacity-40" data-testid="cv-part-confirm"
              :disabled="!note.trim() || loading || store.submitting" @click="confirm"
            >{{ loading ? tx("正在核对价格…") : tx("重拍这 {0} 秒 · 约 ¥{1}", [plan.length_sec, plan.cost_cny.toFixed(2)]) }}</button>
            <p class="text-center text-xs text-slate-300">{{ tx("会另存一版，原来的仍在使用，满意再换。") }}</p>
          </div>
        </template>
        <button v-else-if="!loading" type="button" class="self-start underline underline-offset-4" @click="warning = ''; load()">{{ tx("重新获取价格") }}</button>
      </aside>
    </div>
  </section>
</template>
