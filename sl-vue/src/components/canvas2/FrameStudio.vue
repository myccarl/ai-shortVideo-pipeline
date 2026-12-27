<script setup lang="ts">
import { tx, txServer } from "@/i18n";
// 定格：从任意一版视频里截一帧，改好后当某一镜的首帧。截帧不花钱，改图按张计费，原图一直保留。
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { buildAuthorizedAssetUrl } from "@/api/webApi";
import SaveMaterial from "./SaveMaterial.vue";
import type { StudioShot } from "@/components/studio/studioTypes";
import type { WebFrameOption } from "@/types/web";

const props = defineProps<{
  /** 看的是哪个镜头的视频 */
  shot: StudioShot;
  shots: StudioShot[];
  versionN: number | null;
  /** 从首帧面板进来时直接改这一张 */
  frameN?: number;
  vertical: boolean;
  submitting: boolean;
  error?: string | null;
}>();

const emit = defineEmits<{
  (e: "grab", target: number, payload: { shot: number; version: number; time_sec: number }): void;
  (e: "edit", target: number, n: number, note: string): void;
  (e: "use", target: number, n: number): void;
  (e: "close"): void;
}>();

const FRAME = 1 / 24;
const versionN = ref(props.versionN ?? props.shot.currentVersion);
const version = computed(() => props.shot.versions.find((v) => v.n === versionN.value) ?? props.shot.versions.at(-1) ?? null);

// 截下来的画面可以给这一镜，也可以给下一镜（把两镜接起来）
const targets = computed(() => {
  const at = props.shots.findIndex((s) => s.index === props.shot.index);
  return props.shots.slice(at, at + 2);
});
const targetIndex = ref(props.shot.index);
const target = computed(() => props.shots.find((s) => s.index === targetIndex.value) ?? props.shot);
const frames = computed<WebFrameOption[]>(() => target.value.raw.frame_options ?? []);
/** 0 = 正在看视频 */
const frameN = ref(props.frameN ?? 0);
const frame = computed(() => frames.value.find((f) => f.n === frameN.value) ?? null);
const source = computed(() => {
  const from = frame.value?.origin?.type === "edit" ? frame.value.origin.from : 0;
  return frames.value.find((f) => f.n === from) ?? null;
});
const showSource = ref(false);
const note = ref("");
const confirming = ref(false);
const cost = computed(() => target.value.raw.frame_unit_cost_cny ?? 0);
const canEdit = computed(() => !!target.value.raw.frame_editable);
const willReshoot = computed(() => target.value.isReviewing || !!target.value.raw.reshootable);
const HINTS = [tx("光线换成黄昏暖光"), tx("背景换成纯净的影棚"), tx("去掉画面里的杂物"), tx("商品再亮一点")];

function setTarget(index: number): void {
  targetIndex.value = index;
  frameN.value = 0;
}
watch([frameN, targetIndex, cost], () => { confirming.value = false; showSource.value = false; });
watch(note, () => { confirming.value = false; });

// 新截的、新改好的一张自动放到台面上，闪一下快门
const flash = ref(0);
watch(
  () => [targetIndex.value, Math.max(0, ...frames.value.map((f) => f.n))] as const,
  ([index, n], [oldIndex, old]) => {
    if (index !== oldIndex || n <= old) return;
    frameN.value = n;
    if (frames.value.find((f) => f.n === n)?.origin?.type === "edit") note.value = "";
    flash.value += 1;
  },
);

// ── 视频 ──
const video = ref<HTMLVideoElement | null>(null);
const duration = ref(0);
const time = ref(0);
const playing = ref(false);
const clock = (t: number): string => `${String(Math.floor(t / 60)).padStart(2, "0")}:${(t % 60).toFixed(2).padStart(5, "0")}`;
const played = computed(() => (duration.value ? `${(time.value / duration.value) * 100}%` : "0%"));

function onLoaded(): void {
  duration.value = Number.isFinite(video.value?.duration) ? video.value!.duration : 0;
  time.value = 0;
}
function seek(t: number): void {
  if (!video.value) return;
  video.value.pause();
  time.value = Math.min(Math.max(0, t), duration.value);
  video.value.currentTime = time.value;
}
function togglePlay(): void {
  const el = video.value;
  if (!el) return;
  if (el.paused) void el.play()?.catch(() => undefined);
  else el.pause();
}
function onTime(): void {
  if (video.value && !video.value.seeking) time.value = video.value.currentTime;
}
function grab(): void {
  if (!version.value || props.submitting) return;
  video.value?.pause();
  emit("grab", targetIndex.value, { shot: props.shot.index, version: version.value.n, time_sec: Number(time.value.toFixed(3)) });
}

function edit(): void {
  if (!frame.value || !note.value.trim() || props.submitting) return;
  if (!confirming.value) {
    confirming.value = true;
    return;
  }
  confirming.value = false;
  emit("edit", targetIndex.value, frame.value.n, note.value.trim());
}
function origin(f: WebFrameOption): string {
  const o = f.origin;
  if (o?.type === "edit") return tx("由 #{0} 改成", [o.from]);
  if (o?.type === "compose") return tx("由 {0} 张图合成", [o.refs.length]);
  if (o?.type === "grab") return tx("镜头 {0} · v{1} · {2} 秒", [props.shots.find((s) => s.index === o.shot)?.no ?? o.shot + 1, o.version, o.time.toFixed(2)]);
  return tx("生成的首帧");
}

function onKey(e: KeyboardEvent): void {
  if (e.key === "Escape") {
    e.stopPropagation();
    emit("close");
    return;
  }
  const t = e.target as HTMLElement | null;
  if (frame.value || !version.value || t?.tagName === "TEXTAREA" || t?.tagName === "BUTTON") return;
  if (e.key === " ") togglePlay();
  else if (e.key === "ArrowLeft") seek(time.value - FRAME);
  else if (e.key === "ArrowRight") seek(time.value + FRAME);
  else return;
  e.preventDefault();
  e.stopPropagation();
}
onMounted(() => window.addEventListener("keydown", onKey, true));
onUnmounted(() => window.removeEventListener("keydown", onKey, true));
</script>

<template>
  <section class="satin-navy absolute inset-0 z-30 flex flex-col overflow-y-auto text-slate-200 md:overflow-hidden" role="dialog" :aria-label="tx('定格')" data-testid="cv-frame-studio">
    <header class="flex shrink-0 items-baseline gap-4 px-5 pb-3 pt-5 md:px-10 md:pt-7">
      <h2 class="font-serif text-3xl tracking-wide text-white">{{ tx("定格") }}</h2>
      <p class="hidden text-[13px] text-slate-300 sm:block">{{ tx("停在喜欢的一瞬，改好它，让下一次拍摄从这里开始。") }}</p>
      <button type="button" class="ml-auto h-8 w-8 self-center rounded-full text-white hover:bg-white/10" :aria-label="tx('关闭（Esc）')" @click="emit('close')">✕</button>
    </header>

    <div class="flex min-h-0 flex-1 flex-col gap-6 px-5 pb-6 md:flex-row md:gap-10 md:px-10">
      <!-- 台面 -->
      <div class="flex min-w-0 flex-1 flex-col items-center gap-4 md:min-h-0">
        <div :class="['cv-stage w-full shrink-0 md:h-auto md:min-h-0 md:flex-1', vertical ? 'h-[46vh]' : 'h-[56vw]']">
        <div class="relative overflow-hidden border border-gold-500/70 bg-neutral-950" :style="{ aspectRatio: vertical ? '9 / 16' : '16 / 9', width: `min(100cqw, 100cqh * ${vertical ? 9 / 16 : 16 / 9})` }">
          <video
            v-if="version" v-show="!frame" ref="video" :key="version.url" :src="version.url" class="h-full w-full object-contain" muted playsinline preload="auto"
            data-testid="cv-studio-video" @loadedmetadata="onLoaded" @timeupdate="onTime" @seeked="onTime" @play="playing = true" @pause="playing = false" @click="togglePlay"
          />
          <img v-if="frame" :key="showSource && source ? source.n : frame.n" :src="buildAuthorizedAssetUrl(showSource && source ? source.url : frame.url)" :alt="tx('首帧 #') + frame.n" class="h-full w-full object-contain" data-testid="cv-studio-frame" />
          <p v-if="!version && !frame" class="flex h-full items-center justify-center px-6 text-center text-xs">{{ tx("选一张首帧来改") }}</p>
          <span v-if="submitting" class="cv-developing" />
          <span v-if="flash" :key="flash" class="cv-shutter" />
          <button
            v-if="frame && source" type="button" class="absolute bottom-3 right-3 film bg-black/55 px-3 py-1.5 text-xs text-white" :aria-pressed="showSource"
            data-testid="cv-studio-source" @click="showSource = !showSource"
          >{{ showSource ? tx("看改后") : tx("看原图") }}</button>
        </div>
        </div>

        <!-- 时间线 -->
        <div v-if="!frame && version" class="w-full max-w-[640px] shrink-0 space-y-3">
          <input
            type="range" min="0" :max="duration || 1" step="0.01" :value="time" class="cv-scrub" :style="{ '--played': played }"
            :aria-label="tx('时间点')" data-testid="cv-studio-scrub" @input="seek(Number(($event.target as HTMLInputElement).value))"
          />
          <div class="flex flex-wrap items-center justify-center gap-x-5 gap-y-3 text-[13px]">
            <div class="flex items-center gap-1">
              <button type="button" class="h-9 w-9 text-2xl leading-none hover:text-white" :aria-label="tx('上一帧')" @click="seek(time - FRAME)">‹</button>
              <button type="button" class="h-9 px-2 hover:text-white" @click="togglePlay">{{ playing ? tx("暂停") : tx("播放") }}</button>
              <button type="button" class="h-9 w-9 text-2xl leading-none hover:text-white" :aria-label="tx('下一帧')" @click="seek(time + FRAME)">›</button>
            </div>
            <span class="font-serif text-lg tabular-nums text-gold-200">{{ clock(time) }}</span>
            <button type="button" class="sheen bg-gold-300 px-6 py-2.5 text-neutral-950 disabled:opacity-40" :disabled="submitting || !duration" data-testid="cv-studio-grab" @click="grab">{{ tx("截下这一帧") }}</button>
          </div>
        </div>
        <p v-else-if="frame" class="shrink-0 text-center text-[13px]">
          <span class="font-serif text-lg text-gold-200">#{{ frame.n }}</span> · {{ origin(frame) }}
          <button v-if="version" type="button" class="ml-3 underline underline-offset-4 hover:text-white" data-testid="cv-studio-back" @click="frameN = 0">{{ tx("回到视频") }}</button>
        </p>
      </div>

      <!-- 右侧 -->
      <aside class="flex shrink-0 flex-col gap-6 text-[13px] md:w-[340px] md:overflow-y-auto">
        <p v-if="error" role="alert" class="border-l-2 border-rose-400 pl-3 text-rose-200">{{ txServer(error) }}</p>
        <div v-if="!frame && shot.versions.length > 1">
          <p class="mb-2 text-slate-300">{{ tx("截哪一版") }}</p>
          <div class="flex flex-wrap gap-2">
            <button
              v-for="v in shot.versions" :key="v.n" type="button" :aria-pressed="v.n === version?.n"
              :class="['border px-3 py-1', v.n === version?.n ? 'border-gold-300 text-gold-200' : 'border-white/20 hover:border-white/50']" @click="versionN = v.n"
            >v{{ v.n }}</button>
          </div>
        </div>
        <div v-if="targets.length > 1">
          <p class="mb-2 text-slate-300">{{ tx("给哪个镜头当首帧") }}</p>
          <div class="flex flex-wrap gap-2">
            <button
              v-for="(s, i) in targets" :key="s.index" type="button" :aria-pressed="s.index === targetIndex" :data-testid="`cv-studio-target-${s.index}`"
              :class="['border px-3 py-1', s.index === targetIndex ? 'border-gold-300 text-gold-200' : 'border-white/20 hover:border-white/50']" @click="setTarget(s.index)"
            >{{ tx("镜头 {0}", [s.no]) }}{{ i ? tx("（下一镜）") : "" }}</button>
          </div>
        </div>

        <div v-if="frames.length">
          <p class="mb-2 text-slate-300">{{ tx("镜头 {0} 的首帧", [target.no]) }}</p>
          <div class="flex gap-3 overflow-x-auto pb-2 md:flex-wrap md:overflow-visible" data-testid="cv-studio-strip">
            <button
              v-for="f in frames" :key="f.n" type="button" :aria-pressed="f.n === frameN" :aria-label="tx('首帧 #') + f.n" :data-testid="`cv-studio-frame-${f.n}`"
              :class="['relative shrink-0 border p-[3px] transition-colors', vertical ? 'w-[64px]' : 'w-[100px]', f.n === frameN ? 'border-gold-300' : 'border-transparent hover:border-white/40']" @click="frameN = f.n"
            >
              <img :src="buildAuthorizedAssetUrl(f.url)" alt="" :class="['w-full object-cover', vertical ? 'aspect-[9/16]' : 'aspect-video']" draggable="false" />
              <span class="absolute left-1.5 top-1.5 film bg-black/55 px-1 text-[11px] text-white">#{{ f.n }}</span>
              <span v-if="f.n === target.raw.frame_pick" class="absolute inset-x-[3px] bottom-[3px] bg-gold-300 text-center text-[11px] text-neutral-950">{{ tx("已挑") }}</span>
            </button>
          </div>
        </div>
        <p v-else class="leading-6 text-slate-300">{{ tx("拖动时间线找到想要的画面，按左右方向键可以一帧一帧地挪。截帧不花钱。") }}</p>

        <template v-if="frame">
          <div v-if="canEdit" class="space-y-3 border-t border-white/15 pt-5">
            <label class="block font-serif text-lg text-white" for="cv-studio-note">{{ tx("想改哪里？") }}</label>
            <textarea
              id="cv-studio-note" v-model="note" rows="3" maxlength="300" :placeholder="tx('只写要改的地方，其余保持不变。比如：把杯子换成白色')"
              class="w-full resize-none border border-white/20 bg-white/5 px-3 py-2 text-white placeholder:text-slate-400 focus:border-gold-300 focus:outline-none" data-testid="cv-studio-note"
            />
            <div class="flex flex-wrap gap-x-4 gap-y-1.5 text-xs">
              <button v-for="h in HINTS" :key="h" type="button" class="border-b border-white/20 pb-0.5 hover:border-gold-300 hover:text-white" @click="note = note ? note + tx('，') + h : h">{{ h }}</button>
            </div>
            <div class="flex items-center gap-3">
              <button
                type="button" :disabled="submitting || !note.trim()" data-testid="cv-studio-edit"
                :class="['border px-5 py-2 disabled:opacity-40', confirming ? 'border-rose-400 bg-rose-600 text-white' : 'border-gold-300 text-gold-200 hover:bg-gold-300 hover:text-neutral-950']" @click="edit"
              >{{ submitting ? tx("正在处理…") : confirming ? tx("确认改图 · 约 ¥{0}", [cost.toFixed(2)]) : tx("改这张图 · 约 ¥{0}", [cost.toFixed(2)]) }}</button>
              <button v-if="confirming" type="button" class="text-slate-300" @click="confirming = false">{{ tx("取消") }}</button>
            </div>
            <p class="text-xs text-slate-300">{{ tx("会另出一张，原图保留。") }}</p>
          </div>
          <p v-else class="border-t border-white/15 pt-5 leading-6 text-amber-200">{{ tx("当前的图片模型不支持按原图修改，可以直接拿这张当首帧。") }}</p>

          <SaveMaterial :key="`${targetIndex}-${frame.n}`" :index="targetIndex" :n="frame.n" :submitting="submitting" />
          <div class="space-y-2 md:mt-auto">
            <button type="button" :disabled="submitting || frame.stale" class="sheen w-full bg-gold-300 py-3 text-neutral-950 disabled:opacity-40" data-testid="cv-studio-use" @click="emit('use', targetIndex, frame.n)">
              {{ willReshoot ? tx("用它当首帧，去重拍镜头 {0}", [target.no]) : tx("用它当镜头 {0} 的首帧", [target.no]) }}
            </button>
            <p v-if="willReshoot" class="text-center text-xs text-slate-300">{{ tx("这一步不花钱，重拍前会先报价。") }}</p>
          </div>
        </template>
      </aside>
    </div>
  </section>
</template>

<style>
/* 台面：在剩下的空间里放到最大，画框始终贴着画面 */
.cv-stage { container-type: size; display: grid; place-items: center; }
.cv-scrub { appearance: none; display: block; width: 100%; height: 28px; background: transparent; cursor: ew-resize; }
.cv-scrub::-webkit-slider-runnable-track {
  height: 1px;
  background: linear-gradient(to right, theme("colors.gold.300") var(--played, 0%), rgba(255, 255, 255, 0.3) var(--played, 0%));
}
.cv-scrub::-moz-range-track { height: 1px; background: rgba(255, 255, 255, 0.3); }
.cv-scrub::-moz-range-progress { height: 1px; background: theme("colors.gold.300"); }
.cv-scrub::-webkit-slider-thumb { appearance: none; width: 3px; height: 24px; margin-top: -12px; border: 0; border-radius: 0; background: theme("colors.gold.200"); }
.cv-scrub::-moz-range-thumb { width: 3px; height: 24px; border: 0; border-radius: 0; background: theme("colors.gold.200"); }

/* 快门：一道暖白光很快退去 */
.cv-shutter { position: absolute; inset: 0; pointer-events: none; background: theme("colors.gold.50"); animation: shutter 0.7s cubic-bezier(0.22, 1, 0.36, 1) forwards; }
@keyframes shutter { from { opacity: 0.95; } to { opacity: 0; } }
@media (prefers-reduced-motion: reduce) { .cv-shutter { display: none; } }
</style>
