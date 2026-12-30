<script setup lang="ts">
import { ref, watch } from "vue";
import { getCanvasMedia } from "@/api/commercial";
import { tx } from "@/i18n";
import { problem } from "./labels";

const props = defineProps<{
  project: string; asset?: string; kind: "final" | "frame" | "audio" | "clip"; label: string;
  hideDownload?: boolean;
  revalidate: () => Promise<boolean | undefined>;
}>();
const emit = defineEmits<{ time: [ms: number]; denied: [status: number] }>();
const video = ref<HTMLVideoElement>();
const href = ref("");
const invalid = ref(false);
const retryable = ref(false);
const retrying = ref(false);
const retryCount = ref(0);
const downloading = ref(false);
let previewSignal: AbortSignal | undefined;
let position = 0;
function seek(ms: number) {
  position = ms;
  if (video.value && video.value.readyState >= 1) video.value.currentTime = ms / 1000;
}
function update() {
  if (video.value) emit("time", Math.round(video.value.currentTime * 1000));
}
function rejected(e: unknown) {
  invalid.value = true;
  if (href.value) URL.revokeObjectURL(href.value);
  href.value = "";
  const { status } = problem(e);
  retryable.value = !status || status === 408 || status === 429 || status >= 500;
  if (status && [401, 403, 404, 409].includes(status)) emit("denied", status);
}
// Reopen only the failed preview. Saving the MP4 still requires a new click.
async function retryPreview() {
  const signal = previewSignal;
  if (!retryable.value || retrying.value || !signal || signal.aborted) return;
  retrying.value = true;
  try {
    if (await props.revalidate() && !signal.aborted) retryCount.value++;
  } finally { retrying.value = false; }
}
// A preview Blob cannot prove permission to fetch another copy. Re-read
// through the authenticated media endpoint for every download attempt.
async function download() {
  const signal = previewSignal;
  if (downloading.value || !props.asset || !href.value || !signal || signal.aborted) return;
  downloading.value = true;
  try {
    const blob = await getCanvasMedia(props.project, props.asset, signal);
    if (signal.aborted) return;
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = props.project + ".mp4";
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(link.href), 0);
  } catch (e) {
    if (!signal.aborted) rejected(e);
  } finally { if (!signal.aborted) downloading.value = false; }
}
defineExpose({ seek });
watch([() => props.project, () => props.asset, retryCount], async ([pid, aid], _, cleanup) => {
  href.value = "";
  invalid.value = !aid;
  retryable.value = false;
  position = 0;
  if (!aid) return;
  const signal = new AbortController();
  previewSignal = signal.signal;
  downloading.value = false;
  cleanup(() => {
    signal.abort();
    if (href.value) URL.revokeObjectURL(href.value);
  });
  try {
    const blob = await getCanvasMedia(pid, aid, signal.signal);
    if (!signal.signal.aborted) href.value = URL.createObjectURL(blob);
  } catch (e) { if (!signal.signal.aborted) rejected(e); }
}, { immediate: true });
</script>

<template>
  <figure class="space-y-2 min-w-0">
    <figcaption class="flex items-baseline justify-between gap-2 flex-wrap text-xs text-neutral-500">
      {{ label }}
      <a v-if="kind === 'final' && href && !hideDownload" role="link" tabindex="0" :download="project + '.mp4'"
        class="underline text-gold-700 cursor-pointer" :aria-disabled="downloading"
        @click.prevent="download" @keydown.enter.prevent="download">{{ downloading ? tx("正在核对…") : tx("下载成片") }} ↓</a>
    </figcaption>
    <p v-if="invalid && href && kind === 'final'" class="text-amber-700">
      {{ tx("此浏览器无法播放，可核对权限后下载原片。") }}
    </p>
    <p v-else-if="retryable" class="text-amber-700">
      {{ tx("暂时无法读取媒体。") }}
      <button type="button" class="ml-2 underline" data-testid="canvas-retry-media"
        :disabled="retrying" @click="retryPreview">{{ retrying ? tx("正在核对…") : tx("重试") }}</button>
    </p>
    <p v-else-if="invalid" class="text-amber-700">{{ tx("预览不可用，请重新核实原件及许可。") }}</p>
    <p v-else-if="!href" class="grid place-items-center p-4 bg-neutral-100 text-neutral-600" role="status">{{ tx("正在读取…") }}</p>
    <img v-else-if="kind === 'frame'" class="aspect-video w-full object-contain bg-ink" :src="href" :alt="label" @error="invalid = true" />
    <audio v-else-if="kind === 'audio'" class="w-full max-w-full" controls :src="href" :aria-label="label" @error="invalid = true" />
    <slot v-else-if="$slots.default" :href="href" />
    <video v-else ref="video" class="w-full bg-ink object-contain" :class="kind === 'final' ? 'h-[48vh]' : 'aspect-video'"
      :data-testid="'canvas-' + kind" :aria-label="label" controls controlslist="nodownload" playsinline :src="href" @error="invalid = true"
      @loadedmetadata="seek(position)" @seeked="update" @timeupdate="update" />
  </figure>
</template>
