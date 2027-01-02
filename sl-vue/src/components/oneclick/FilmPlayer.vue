<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { tx } from "@/i18n";

interface Shot {
  image: string;
  clip: string;
  duration: number;
  text: string;
  zoom?: number;
  hideText?: boolean;
}
const props = defineProps<{ shots: Shot[]; ratio: string; title: string }>();
const emit = defineEmits<{ shot: [index: number]; exporting: [progress: number]; error: [message: string] }>();
const panel = ref<HTMLDivElement>();
const screen = ref<HTMLCanvasElement>();
const elapsed = ref(0);
const playing = ref(false);
const progress = ref(-1);
const busy = computed(() => progress.value >= 0);
const duration = computed(() => props.shots.reduce((n, shot) => n + shot.duration, 0));
const playLabel = computed(() => playing.value ? tx("暂停") : tx("播放"));

function clock(t: number): string {
  return [Math.floor(t / 60), Math.floor(t % 60)].map(n => String(n).padStart(2, "0")).join(":");
}

// Keep words intact in English and Russian. Show at most two lines at a time.
function captions(ctx: CanvasRenderingContext2D, text: string): string[][] {
  const width = ctx.canvas.width * 0.86;
  const lines: string[] = [];
  let line = "";
  for (const token of text.trim().match(/[\r\n]+|[\p{L}\p{M}\p{N}’'-]+|./gu) || []) {
    if (/^[\r\n]/.test(token)) {
      if (line.trim()) lines.push(line.trim());
      line = "";
      continue;
    }
    const split = /\p{Script=Han}/u.test(token) || ctx.measureText(token).width > width;
    for (const word of split ? [...token] : [token]) {
      if (line.trim() && ctx.measureText(line + word).width > width && !/^[。！？；，、”」!?,.]/.test(word)) {
        lines.push(line.trim());
        line = "";
      }
      line += word;
    }
  }
  if (line.trim()) lines.push(line.trim());
  const cues = [];
  for (let i = 0; i < lines.length; i += 2) cues.push(lines.slice(i, i + 2));
  return cues;
}

const images = new Map<string, HTMLImageElement>();
const videos = new Map<string, HTMLVideoElement>();
let active: HTMLVideoElement | undefined;
let current = -1;
let scenes: { start: number; end: number; cues: string[][] }[] = [];
let ctx: CanvasRenderingContext2D | null = null;

function redraw() {
  if (!playing.value) draw();
}
function configure() {
  const canvas = screen.value;
  if (!canvas) return;
  const [w, h] = props.ratio === "16:9" ? [1280, 720] : props.ratio === "1:1" ? [960, 960] : [720, 1280];
  if (canvas.width !== w || canvas.height !== h) {
    canvas.width = w;
    canvas.height = h;
  }
  const context = canvas.getContext("2d", { alpha: false });
  if (!context) return;
  ctx = context;
  ctx.font = '600 ' + (w > h ? 35 : w === h ? 40 : 41) + 'px -apple-system, BlinkMacSystemFont, "PingFang SC", "Segoe UI", sans-serif';
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  let end = 0;
  scenes = props.shots.map(shot => {
    if (shot.image && !images.has(shot.image)) {
      const image = new Image();
      image.onload = redraw;
      image.src = shot.image;
      images.set(shot.image, image);
    }
    if (shot.clip && !videos.has(shot.clip)) {
      const video = document.createElement("video");
      video.muted = video.playsInline = true;
      video.preload = "auto";
      video.onloadeddata = video.onseeked = redraw;
      video.src = shot.clip;
      videos.set(shot.clip, video);
    }
    const start = end;
    end += shot.duration;
    return { start, end, cues: shot.hideText ? [] : captions(context, shot.text) };
  });
  elapsed.value = Math.min(elapsed.value, end);
  draw();
}

// Preview and export share one clock and one canvas, including cuts, zoom and captions.
function draw() {
  if (!ctx || !scenes.length) return;
  const time = elapsed.value;
  const i = scenes.findIndex(scene => scene.end > time);
  const index = i < 0 ? scenes.length - 1 : i;
  const { start, cues } = scenes[index];
  const shot = props.shots[index];
  const fraction = Math.min(1, (time - start) / shot.duration);
  const changed = index !== current;
  if (changed) {
    current = index;
    emit("shot", index);
  }
  const video = videos.get(shot.clip);
  if (active !== video) {
    active?.pause();
    active = video;
  }
  if (video && Number.isFinite(video.duration)) {
    const speed = Math.max(0.3, Math.min(1.5, video.duration / shot.duration));
    const pos = Math.max(0, Math.min(video.duration - 0.04, (time - start) * speed));
    if (video.playbackRate !== speed) video.playbackRate = speed;
    if (!video.seeking && Math.abs(video.currentTime - pos) > (playing.value && !changed ? 0.16 : 0.035)) video.currentTime = pos;
    if (playing.value && video.paused && pos < video.duration - 0.04) void video.play().catch(() => {});
  }

  const { width: w, height: h } = ctx.canvas;
  ctx.fillStyle = "#1e1e1e";
  ctx.fillRect(0, 0, w, h);
  const source = video && video.readyState >= 2 ? video : images.get(shot.image);
  if (source) {
    const [sw, sh] = source instanceof HTMLVideoElement ? [source.videoWidth, source.videoHeight] : [source.naturalWidth, source.naturalHeight];
    if (sw && sh) {
      const scale = Math.max(w / sw, h / sh) * (shot.zoom || 1) * (video ? 1 : 1 + 0.045 * fraction);
      ctx.drawImage(source, (w - sw * scale) / 2, (h - sh * scale) * 0.43, sw * scale, sh * scale);
    }
  }
  if (!cues.length) return;
  const lines = cues[Math.min(cues.length - 1, Math.floor(fraction * cues.length))];
  const spacing = w > h ? 48 : 58;
  const bottom = h * (w > h ? 0.885 : 0.84);
  const shade = ctx.createLinearGradient(0, bottom - spacing * 3.4, 0, h);
  shade.addColorStop(0, "transparent");
  shade.addColorStop(0.7, "rgba(4,6,12,.58)");
  shade.addColorStop(1, "rgba(4,6,12,.7)");
  ctx.fillStyle = shade;
  ctx.fillRect(0, 0, w, h);
  ctx.save();
  ctx.shadowColor = "#000b";
  ctx.shadowBlur = 6;
  ctx.shadowOffsetY = 2;
  ctx.fillStyle = "#fff";
  for (const [n, line] of lines.entries()) ctx.fillText(line, w / 2, bottom - spacing * (lines.length - 1 - n), w * 0.91);
  ctx.restore();
}

let frame = 0;
let started = 0;
let recorder: MediaRecorder | undefined;
let restoreAt = 0;

function pause() {
  if (busy.value) return;
  cancelAnimationFrame(frame);
  playing.value = false;
  active?.pause();
}
function seek(t: number) {
  if (busy.value) return;
  elapsed.value = Math.min(duration.value, Math.max(0, t));
  started = performance.now() - elapsed.value * 1000;
  draw();
}
function seekShot(index: number) {
  if (scenes[index]) seek(scenes[index].start);
}
function report(percent: number) {
  if (progress.value === percent) return;
  progress.value = percent;
  emit("exporting", percent);
}
function tick() {
  elapsed.value = Math.min(duration.value, (performance.now() - started) / 1000);
  draw();
  if (busy.value) report(Math.floor(100 * elapsed.value / duration.value));
  if (elapsed.value < duration.value) frame = requestAnimationFrame(tick);
  else if (recorder?.state === "recording") recorder.stop();
  else pause();
}
function play() {
  started = performance.now() - elapsed.value * 1000;
  playing.value = true;
  tick();
}
function toggle() {
  if (busy.value) return;
  if (playing.value) return pause();
  if (elapsed.value >= duration.value) seek(0);
  play();
}

function cancelExport() {
  if (!recorder) return;
  recorder.onstop = recorder.onerror = null;
  if (recorder.state === "recording") recorder.stop();
  recorder.stream.getTracks().forEach(track => track.stop());
  recorder = undefined;
  report(-1);
  pause();
  seek(restoreAt);
}
function exportError() {
  cancelExport();
  emit("error", tx("导出失败，请保持预览窗口打开后重试。"));
}
function download() {
  if (busy.value || !duration.value) return;
  const type = ["video/mp4;codecs=avc1.42E01F", "video/webm;codecs=vp8", "video/webm"]
    .find(mime => window.MediaRecorder?.isTypeSupported(mime));
  if (!type || !screen.value?.captureStream) return emit("error", tx("此浏览器无法导出视频，请使用新版 Chrome。"));
  const chunks: Blob[] = [];
  let stream: MediaStream | undefined;
  try {
    stream = screen.value.captureStream(24);
    recorder = new MediaRecorder(stream, { mimeType: type, videoBitsPerSecond: 3600000 });
    pause();
    restoreAt = elapsed.value;
    seek(0);
    recorder.ondataavailable = event => { if (event.data.size) chunks.push(event.data); };
    recorder.onerror = exportError;
    recorder.onstop = () => {
      if (!chunks.length) return exportError();
      const url = URL.createObjectURL(new Blob(chunks, { type }));
      const link = document.createElement("a");
      link.href = url;
      link.download = (props.title || "film").replace(/[\\/:*?"<>|]/g, "_") + (type.includes("mp4") ? ".mp4" : ".webm");
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 60000);
      cancelExport();
    };
    recorder.start();
    report(0);
    play();
  } catch {
    if (!recorder) stream?.getTracks().forEach(track => track.stop());
    exportError();
  }
}

const expanded = ref(false);
const nativeFull = ref(false);
const fullLabel = computed(() => nativeFull.value || expanded.value ? tx("退出全屏") : tx("全屏"));
function syncFull() {
  nativeFull.value = document.fullscreenElement === panel.value;
}
async function fullscreen() {
  if (nativeFull.value) return document.exitFullscreen();
  if (!expanded.value && panel.value?.requestFullscreen) {
    try {
      await panel.value.requestFullscreen();
      return;
    } catch { /* Use the viewport on browsers without element fullscreen. */ }
  }
  expanded.value = !expanded.value;
}
function escape(e: KeyboardEvent) {
  if (e.key === "Escape") expanded.value = false;
}

watch([() => props.shots, () => props.ratio], configure, { deep: true });
onMounted(() => {
  configure();
  document.addEventListener("fullscreenchange", syncFull);
  document.addEventListener("keydown", escape);
});
onBeforeUnmount(() => {
  cancelExport();
  pause();
  document.removeEventListener("fullscreenchange", syncFull);
  document.removeEventListener("keydown", escape);
  for (const image of images.values()) image.onload = null;
  for (const video of videos.values()) {
    video.onseeked = video.onloadeddata = null;
    video.removeAttribute("src");
    video.load();
  }
});
defineExpose({ pause, seekShot, download, cancelExport });
</script>

<template>
  <div ref="panel" class="film-player" :class="{ expanded }">
    <div class="fp-screen">
      <canvas ref="screen" :aria-label="title" @click="toggle" />
      <button v-if="busy" class="fp-cancel" type="button" @click="cancelExport" :title="tx('取消导出')" :aria-label="tx('取消导出')">
        {{ tx("正在导出") }} {{ progress }}%
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M5 5L19 19M5 19L19 5" /></svg>
      </button>
    </div>
    <div class="fp-bar">
      <button type="button" @click="toggle" :disabled="busy" :title="playLabel" :aria-label="playLabel">
        <svg viewBox="0 0 24 24" fill="currentColor"><path :d="playing ? 'M5 4h5v16H5zM14 4h5v16h-5z' : 'M6 3.8q0-1.3 1.4-.6l13.1 7.9q1.3.9 0 1.8L7.4 20.8Q6 21.5 6 20.2Z'" /></svg>
      </button>
      <div class="fp-time">{{ clock(elapsed) }} <span>/ {{ clock(Math.round(duration)) }}</span></div>
      <input type="range" min="0" :max="duration" step=".001" :style="{ '--progress': (100 * elapsed / (duration || 1)) + '%' }"
        :disabled="busy" :value="elapsed" @input="seek(($event.target as HTMLInputElement).valueAsNumber)" :aria-label="tx('播放进度')" />
      <button type="button" @click="fullscreen" :title="fullLabel" :aria-label="fullLabel">
        <svg viewBox="0 0 24 24" stroke="currentColor" stroke-width="2" fill="none" stroke-linecap="round">
          <path :d="expanded || nativeFull ? 'M9 3v6H3M15 3v6h6M3 15h6v6M21 15h-6v6' : 'M9 4H4v5M15 4h5v5M4 15v5h5M20 15v5h-5'" />
        </svg>
      </button>
    </div>
  </div>
</template>

<style scoped>
.film-player { display:flex; flex-direction:column; position:relative; width:100%; height:100%; min-height:0; min-width:0; overflow:hidden; color:#f3f4f6; background:#0f0f0f; container-type:inline-size; }
.film-player:fullscreen, .expanded { width:100vw; height:100dvh; }
.expanded { position:fixed; inset:0; z-index:100; }
.fp-screen { position:relative; flex:1; min-height:0; min-width:0; }
canvas { position:absolute; inset:0; object-fit:contain; width:100%; height:100%; cursor:pointer; }
.fp-bar { display:flex; align-items:center; gap:10px; height:46px; flex-shrink:0; padding:0 10px; color:#e7e8ed; background:#1e1e1e; }
button { display:grid; place-items:center; flex:none; width:32px; height:32px; }
button:not(:disabled):hover { background:#ffffff14; color:var(--s0); }
svg { width:18px; height:18px; }
input { margin:0; padding:0; appearance:none; width:auto; flex:1; min-width:24px; cursor:pointer; height:28px; background:linear-gradient(to right,var(--s0) var(--progress),#767676 var(--progress)) center / 100% 3px no-repeat; }
input::-webkit-slider-thumb { appearance:none; width:10px; height:10px; border-radius:50%; background:var(--s0); }
input::-moz-range-thumb { width:10px; height:10px; background:var(--s0); border:none; }
:focus-visible { outline:2px solid var(--s0); }
:disabled { cursor:default; }
.fp-time { font-size:11px; font-weight:500; font-variant-numeric:tabular-nums; white-space:nowrap; }
.fp-time span { color:#dcdcdc; }
.fp-cancel { position:absolute; top:10px; right:10px; background:#1e1e1edd; color:white; font-size:12px; height:auto; width:auto; display:flex; gap:9px; padding:7px 11px; }
.fp-cancel svg { width:13px; height:13px; }
@container (max-width:320px) { .fp-bar { gap:6px; padding:0 5px; } }
</style>
