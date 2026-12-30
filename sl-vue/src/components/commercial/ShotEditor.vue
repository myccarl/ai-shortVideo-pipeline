<script setup lang="ts">
import { computed, onScopeDispose, ref } from "vue";
import { useRouter } from "vue-router";
import SequencePanel from "./SequencePanel.vue";
import PicturePanel from "./PicturePanel.vue";
import SoundPanel from "./SoundPanel.vue";
import CaptionStylePanel from "./CaptionStylePanel.vue";
import { clip, spans, sameTimes } from "./captionTiming";
import type { CaptionTimes, Cue, FramePair, CaptionStyle, ShotEffect, Cut, Slot, Picture, PictureUpload, Proposal } from "@/api/commercial";
import DialoguePanel from "./DialoguePanel.vue";
import { audition, type Changes, type Dialogue, refineVersion, getCanvasReceipt, type Adjustment, type Editor, type Version } from "@/api/commercial";
import { tx, txServer } from "@/i18n";
import { sceneLabel } from "@/utils/time";
import { canvasRoute, clock, problem, sameUser, transitionNames } from "./labels";
import MediaAsset from "./MediaAsset.vue";

const props = defineProps<{ source: Version; editor: Editor; revalidate: () => Promise<boolean | undefined> }>();
const emit = defineEmits<{ denied: [status: number] }>();
const router = useRouter();
const initial: Adjustment = { zoom: 100, x: 0, y: 0, brightness: 0, contrast: 100, saturation: 100 };
const sliders: [keyof Adjustment, string, number, number][] = [
  ["zoom", tx("缩放"), 100, 135], ["x", tx("水平取景"), -100, 100], ["y", tx("垂直取景"), -100, 100],
  ["brightness", tx("亮度"), -20, 20], ["contrast", tx("对比度"), 60, 140], ["saturation", tx("饱和度"), 0, 160],
];
const edits = ref({ ...props.editor.adjustments });
const saved = ref(props.source.project_id !== props.editor.master_id);
const masters = props.editor.master_shots ?? props.editor.shots;
const original: Slot[] = props.editor.shots.map(s => ({
  shot_id: s.shot_id, origin_id: s.origin_id ?? s.shot_id, transition: s.transition, frames: s.end_frame-s.start_frame,
}));
const sequence = ref<Slot[]>(original);
const history = ref<{ slots: Slot[]; index: number }[]>([]);
let nextId = 1 + Math.max(...masters.concat(props.editor.shots).map(s => Number(s.shot_id.slice(1))));
function slotChanged(slot: Slot, i: number) {
  const old = original[i];
  return slot.shot_id !== old?.shot_id || slot.frames !== old.frames ||
    slot.transition?.effect !== old.transition?.effect || slot.transition?.frames !== old.transition?.frames;
}
const arranged = computed(() => sequence.value.length !== original.length || sequence.value.some(slotChanged));
const cuts = computed<Cut[]>(() => {
  if (saved.value || !arranged.value) return props.editor.shots;
  let end = 0;
  return sequence.value.map(s => {
    const src = masters.find(c => c.shot_id === s.origin_id)!;
    const start = end;
    end += s.frames;
    return { ...src, shot_id: s.shot_id, transition: s.transition, origin_id: s.origin_id, start_frame: start, end_frame: end,
      source_frame: end === src.end_frame ? Math.max(start, src.start_frame) : src.start_frame };
  });
});
const fps = props.editor.fps;
const length = computed(() => cuts.value[cuts.value.length - 1].end_frame);
const frame = ref(0);
const index = computed(() => Math.max(0, cuts.value.findIndex(c => frame.value < c.end_frame)));
const cut = computed(() => cuts.value[index.value]);
const originId = (s: Cut) => s.origin_id || s.shot_id;
const sections = computed(() => masters.filter(s => s.start_frame < cut.value.end_frame && s.end_frame > cut.value.start_frame));
const recut = computed(() => !!props.editor.master_shots || (!saved.value && arranged.value));
const sourceCut = computed(() => masters.find(s => s.shot_id === originId(cut.value))!);
const sourceOffset = computed(() => saved.value ? 0 : (cut.value.source_frame ?? cut.value.start_frame) - cut.value.start_frame);
function sourceTime(frame: number) {
  if (saved.value) return frame;
  return Math.min(sourceCut.value.end_frame-1, frame + sourceOffset.value);
}
function applySequence(slots: Slot[], position: number, undo = false) {
  if (!undo) history.value.push({ slots: sequence.value, index: index.value });
  // The outgoing transition travels with its shot. A shorter neighbour limits its duration.
  sequence.value = slots.map((s, i) => {
    if (!s.transition) return s;
    const frames = Math.min(s.transition.frames, s.frames, slots[i+1]?.frames ?? 0);
    return { ...s, transition: frames ? { ...s.transition, frames } : undefined };
  });
  compare.value = false;
  error.value = "";
  select(cuts.value[position].start_frame);
}
function undoSequence() {
  const prev = history.value.pop();
  if (prev) applySequence(prev.slots, prev.index, true);
}
const canArrange = computed(() => props.editor.pictures_hash && props.editor.editable && !saved.value);
const dragging = ref(-1);
function moveShot(from: number, to: number) {
  if (from < 0 || from === to || !canArrange.value || busy.value || !ready.value) return;
  const slots = sequence.value.slice();
  const [shot] = slots.splice(from, 1);
  slots.splice(to, 0, shot);
  applySequence(slots, to);
}
function insertShot(origin_id: string) {
  const src = masters.find(s => s.shot_id === origin_id)!;
  const slots = sequence.value.slice();
  slots.splice(index.value+1, 0, { origin_id, shot_id: "S"+nextId++, frames: src.end_frame-src.start_frame });
  applySequence(slots, index.value+1);
}
function retained<T>(values: Record<string, T>) {
  const ids = new Set(sequence.value.map(s => s.shot_id));
  return Object.fromEntries(Object.entries(values).filter(([id]) => ids.has(id)));
}
const tune = computed(() => edits.value[cut.value.shot_id] ?? initial);
const video = ref<HTMLVideoElement>();
const playing = ref(false);
const loop = ref(true);
const compare = ref(false);
const busy = ref(false);
const error = ref("");
const ready = ref(false);
const thumbs = ref<string[]>([]);
const at = (n: number) => clock(1000 * n / fps);
const equal = (a = initial, b = initial) => sliders.every(([k]) => a[k] === b[k]);
const tab = ref(props.editor.pictures_hash ? "takes" : props.editor.cues ? "dialogue" : "picture");
const pictures = ref<Record<string, Picture>>({ ...props.editor.pictures });
const media = ref<Record<string, PictureUpload>>({});
const proposal = ref<Proposal>();
const posters = ref<Record<string, string>>({});
const auditionVideo = ref<HTMLVideoElement>();
const panelKey = ref(0);
function resetPicture(value?: Picture) {
  const id = cut.value.shot_id;
  if (value) pictures.value[id] = value;
  else delete pictures.value[id];
  delete media.value[id];
  delete posters.value[id];
  panelKey.value++;
  error.value = "";
}
function thumbnail(canvas: HTMLCanvasElement, source: HTMLVideoElement) {
  canvas.width = 108;
  canvas.height = 148;
  const height = source.videoWidth * canvas.height / canvas.width;
  canvas.getContext("2d")?.drawImage(source, 0, (source.videoHeight - height) / 2,
    source.videoWidth, height, 0, 0, canvas.width, canvas.height);
  return canvas.toDataURL("image/jpeg", .82);
}
function adopt(item: Proposal, id = cut.value.shot_id) {
  pictures.value[id] = item.picture;
  if (item.upload) media.value[id] = item.upload;
  else delete media.value[id];
  const el = auditionVideo.value;
  if (el && el.readyState >= 2) posters.value[id] = thumbnail(document.createElement("canvas"), el);
  else delete posters.value[id];
  error.value = "";
  compare.value = false;
  modal.value?.close();
}
function samePicture(a?: Picture, b?: Picture) {
  if (!a || !b) return a === b;
  return (Object.keys(a) as (keyof Picture)[]).every(key => a[key] === b[key]);
}
const times = ref<CaptionTimes>({ ...props.editor.caption_times });
function editTiming(section: Cut, cue: Cue, ranges: FramePair[]) {
  const key = section.shot_id + "." + cue.id;
  if (!ranges.length || sameTimes(ranges, spans(undefined, section, cue))) delete times.value[key];
  else times.value[key] = ranges;
  compare.value = false;
  error.value = "";
}
function timingChanged(c: Cut, section: Cut) {
  return props.editor.cues?.[section.shot_id].some(cue => !sameTimes(
    clip(spans(times.value, section, cue), c), clip(spans(props.editor.caption_times, section, cue), c)));
}
const styles = ref({ ...props.editor.caption_styles });
function styleAt(c: Cut) {
  return (saved.value ? props.editor.caption_styles : styles.value)?.[c.shot_id];
}
function styleChanged(c: Cut) {
  const a = styleAt(c), b = props.editor.caption_styles?.[c.shot_id];
  return a?.preset !== b?.preset || a?.size !== b?.size || a?.x !== b?.x || a?.y !== b?.y;
}
function styleCaption(value?: CaptionStyle) {
  const id = cut.value.shot_id;
  if (value) styles.value[id] = value;
  else delete styles.value[id];
  compare.value = false;
  error.value = "";
}
const dialogue = ref<Changes["dialogue"]>({ ...props.editor.dialogue });
const recordings = ref<Changes["recordings"]>({});
const music = ref(props.editor.soundtrack?.music_db ?? 0);
const muted = ref(props.editor.soundtrack?.mute_music ?? false);
const musicChanged = computed(() => music.value !== (props.editor.soundtrack?.music_db ?? 0) ||
  muted.value !== !!props.editor.soundtrack?.mute_music);
const effects = ref({ ...props.editor.soundtrack?.effects });
const effectFiles = ref<Changes["recordings"]>({});
function effectAt(c: Cut) {
  if (saved.value) return props.editor.soundtrack?.effects[c.shot_id];
  const fx = effects.value[c.shot_id];
  return fx && { ...fx, offset_frames: Math.min(fx.offset_frames, c.end_frame - c.start_frame - 1) };
}
function effectChanged(c: Cut) {
  const a = effectAt(c), b = props.editor.soundtrack?.effects[c.shot_id];
  return a?.take !== b?.take || a?.gain_db !== b?.gain_db || a?.offset_frames !== b?.offset_frames;
}
function setMusic(db: number, mute: boolean) {
  music.value = db;
  muted.value = mute;
  compare.value = false;
  error.value = "";
}
function setEffect(value?: ShotEffect, upload?: Changes["recordings"][string]) {
  const id = cut.value.shot_id;
  if (upload) effectFiles.value[id] = upload;
  else if (!value || value.take === props.editor.soundtrack?.effects[id]?.take) delete effectFiles.value[id];
  if (value) effects.value[id] = value;
  else delete effects.value[id];
  compare.value = false;
  error.value = "";
}
const auditionUrl = ref("");
const listening = ref(false);
const modal = ref<HTMLDialogElement>();
const controller = new AbortController();
const changes = computed(() => ({ dialogue: dialogue.value, caption_times: times.value, caption_styles: retained(styles.value),
  soundtrack: { music_db: music.value, mute_music: muted.value,
    effects: Object.fromEntries(cuts.value.filter(effectAt).map(c => [c.shot_id, effectAt(c)!])) },
  recordings: { ...recordings.value, ...Object.fromEntries(Object.entries(retained(effectFiles.value)).map(([id, file]) => ["fx_"+id, file])) },
  pictures: retained(pictures.value), media: retained(media.value),
  sequence: arranged.value ? sequence.value : undefined }));
const dirty = computed(() => musicChanged.value || arranged.value || !!changed.value.length);
const hasEdits = computed(() => !!(recut.value || Object.keys(times.value).length || Object.keys(styles.value).length || music.value || muted.value || Object.keys(effects.value).length || Object.keys(pictures.value).length || Object.keys(edits.value).length || Object.keys(dialogue.value).length));
function sameDialogue(a?: Dialogue, b?: Dialogue) {
  if (!a || !b) return a === b;
  return a.mute === b.mute && a.gain_db === b.gain_db && a.take === b.take &&
    Object.keys(a.captions).length === Object.keys(b.captions).length &&
    Object.keys(a.captions).every(k => a.captions[k] === b.captions[k]);
}
const changed = computed(() => cuts.value.filter((c,i) => (!saved.value && slotChanged(sequence.value[i], i)) ||
  styleChanged(c) || effectChanged(c) || !equal(edits.value[c.shot_id], props.editor.adjustments[c.shot_id]) ||
  !samePicture(pictures.value[c.shot_id], props.editor.pictures?.[c.shot_id]) ||
  masters.some(m => m.start_frame < c.end_frame && m.end_frame > c.start_frame &&
    (timingChanged(c, m) || !sameDialogue(dialogue.value[m.shot_id], props.editor.dialogue?.[m.shot_id])))));
function editVoice(id: string, value?: Dialogue, reset = false) {
  if (reset || !value?.take) delete recordings.value[id];
  if (value && (value.gain_db || value.mute || value.take || Object.keys(value.captions).length)) dialogue.value[id] = value;
  else delete dialogue.value[id];
  error.value = "";
  compare.value = false;
}
function replaceVoice(id: string, file: Changes["recordings"][string], digest: string) {
  recordings.value[id] = file;
  editVoice(id, { ...(dialogue.value[id] ?? { captions: {}, gain_db: 0 }), take: digest, mute: false });
}
function releaseAudition() {
  if (auditionUrl.value) URL.revokeObjectURL(auditionUrl.value);
  auditionUrl.value = "";
  proposal.value = undefined;
}
const listeningShot = ref("");
async function listen(candidate?: Proposal, target = cut.value.shot_id) {
  if (busy.value || saved.value || !props.editor.editable) return;
  video.value?.pause();
  listening.value = busy.value = true;
  listeningShot.value = target;
  error.value = "";
  try {
    const id = listeningShot.value;
    const request = { ...changes.value, pictures: { ...changes.value.pictures }, media: { ...changes.value.media } };
    if (candidate) {
      request.pictures[id] = candidate.picture;
      if (candidate.upload) request.media[id] = candidate.upload;
      else delete request.media[id];
    }
    const blob = await audition(props.source, props.editor, retained(edits.value), id, request, controller.signal);
    if (disposed) return;
    proposal.value = candidate;
    auditionUrl.value = URL.createObjectURL(blob);
    modal.value?.showModal();
  } catch (e) {
    if (disposed) return;
    const issue = problem(e);
    const data = (e as { response?: { data?: unknown } }).response?.data;
    if (data instanceof Blob) {
      const detail = await data.text().then(t => JSON.parse(t).detail).catch(() => undefined);
      if (typeof detail === "string") issue.message = detail;
    }
    error.value = issue.message;
    if ([401, 403, 404].includes(issue.status ?? 0)) emit("denied", issue.status!);
  } finally { listening.value = busy.value = false; }
}
const preview = computed(() => {
  if (saved.value || compare.value) return {};
  const a = tune.value;
  return {
    transform: 'scale(' + a.zoom / 100 + ')',
    transformOrigin: (50 + a.x / 2) + '% ' + (50 + a.y / 2) + '%',
    filter: 'brightness(' + (100 + a.brightness) + '%) contrast(' + a.contrast + '%) saturate(' + a.saturation + '%)',
  };
});
function update(value: Adjustment) {
  const id = cut.value.shot_id;
  if (value.zoom === 100) value.x = value.y = 0;
  if (equal(value)) delete edits.value[id];
  else edits.value[id] = value;
  compare.value = false;
  error.value = "";
}
function seek(n: number) {
  frame.value = Math.max(0, Math.min(length.value - 1, n));
  // Seek inside the frame, including when its boundary is a repeating decimal.
  if (video.value && ready.value) video.value.currentTime = (sourceTime(frame.value) + 0.1) / fps;
}
function select(n: number) {
  video.value?.pause();
  seek(n);
}
function switchMode() {
  video.value?.pause();
  ready.value = compare.value = false;
  const id = cut.value.shot_id;
  saved.value = !saved.value;
  frame.value = cuts.value.find(s => s.shot_id === id)?.start_frame ?? 0;
}
function focusNote(ms: number | null, shotId: string | undefined, category: string, edit: boolean) {
  if (busy.value) return;
  // Keep the original offset within a shot even when the draft has been reordered.
  const at = ms === null ? null : Math.floor(ms * fps / 1000);
  const original = props.editor.shots.find(s => shotId ? s.shot_id === shotId :
    at !== null && at >= s.start_frame && at < s.end_frame);
  if (edit && saved.value) switchMode();
  const match = cuts.value.find(s => s.shot_id === original?.shot_id);
  if (original && !match) {
    error.value = tx("草稿中已删除该镜头，可切回已保存版查看。");
    return;
  }
  error.value = "";
  if (at !== null) {
    const offset = Math.max(0, at - (original?.start_frame ?? 0));
    select(match ? Math.min(match.end_frame - 1, match.start_frame + offset) : at);
  }
  if (edit) {
    compare.value = false;
    tab.value = !props.editor.cues ? "picture" : category === "声音" ? "sound" :
      ["字幕", "口播"].includes(category) ? "dialogue" : "picture";
  }
}
defineExpose({ focusNote });
let tick = 0;
function sync() {
  const el = video.value;
  if (!el || el.paused) return;
  const sourceFrame = Math.floor(el.currentTime * fps + 1e-5);
  const n = sourceFrame - sourceOffset.value;
  const draft = recut.value && !saved.value;
  if ((draft || loop.value) && (n >= cut.value.end_frame || (draft && sourceFrame >= sourceCut.value.end_frame))) {
    if (loop.value) seek(cut.value.start_frame);
    else if (index.value+1 < cuts.value.length) seek(cut.value.end_frame);
    else el.pause();
  } else frame.value = Math.max(0, Math.min(length.value - 1, n));
  tick = requestAnimationFrame(sync);
}
function start() {
  playing.value = true;
  cancelAnimationFrame(tick);
  sync();
}
function ended() {
  if (loop.value) {
    seek(cut.value.start_frame);
    void video.value?.play();
  } else if (recut.value && !saved.value && index.value+1 < cuts.value.length) {
    seek(cut.value.end_frame);
    void video.value?.play();
  }
}
function play() {
  if (playing.value) video.value?.pause();
  else {
    if (frame.value === length.value - 1) seek(loop.value ? cut.value.start_frame : 0);
    void video.value?.play();
  }
}
let disposed = false;
let sampler: HTMLVideoElement | undefined;
function stopSampler() {
  if (!sampler) return;
  sampler.onseeked = sampler.onloadedmetadata = null;
  sampler.removeAttribute("src");
  sampler.load();
  sampler = undefined;
}
function loaded() {
  ready.value = true;
  seek(frame.value);
  stopSampler();
  thumbs.value = [];
  const sample = sampler = document.createElement("video");
  sample.muted = true;
  const canvas = document.createElement("canvas");
  if (!canvas.getContext("2d") || !video.value) return;
  let n = 0;
  const samples = saved.value ? props.editor.shots : masters;
  const next = () => { sample.currentTime = (samples[n].start_frame + samples[n].end_frame) / (2 * fps); };
  sample.onloadedmetadata = next;
  sample.onseeked = () => {
    thumbs.value.push(thumbnail(canvas, sample));
    if (++n < samples.length) next();
    else stopSampler();
  };
  sample.src = video.value.src;
}
onScopeDispose(() => {
  disposed = true;
  controller.abort();
  releaseAudition();
  stopSampler();
  cancelAnimationFrame(tick);
});
async function save() {
  if (busy.value || !dirty.value || !props.editor.editable || saved.value || !ready.value) return;
  video.value?.pause();
  busy.value = true;
  error.value = "";
  const id = crypto.randomUUID();
  const { source, editor } = props;
  try {
    const result = await refineVersion(source, editor, retained(edits.value), id, changes.value);
    if (!sameUser(result, source) || result.order_id !== source.order_id || result.request_id !== id ||
        result.parent_version !== source.version || !result.available) throw Error();
    if (!disposed) await router.push(canvasRoute(result.project_id));
  } catch (e) {
    if (disposed) return;
    const issue = problem(e);
    if (!issue.status || issue.status >= 500) {
      const receipt = await getCanvasReceipt(source.order_id, id).catch(() => undefined);
      if (disposed) return;
      if (receipt?.found && sameUser(receipt, source) && receipt.order_id === source.order_id &&
          receipt.request_id === id && receipt.project_id) {
        await router.push(canvasRoute(receipt.project_id));
        return;
      }
    }
    error.value = issue.message;
    if ([401, 403, 404].includes(issue.status ?? 0)) emit("denied", issue.status!);
    else await props.revalidate();
  } finally { busy.value = false; }
}
</script>

<template>
  <section class="editor bg-white border border-neutral-200" data-testid="shot-editor">
    <dialog ref="modal" class="m-auto p-3 bg-white text-neutral-800 w-[min(92vw,420px)] backdrop:bg-black/70" @close="releaseAudition">
      <div class="flex justify-between items-center mb-2">
        <b v-if="listeningShot.startsWith('join-')">{{ tx("预览转场") }} · {{ listeningShot.slice(5) }} → {{ cuts.find((_,i) => cuts[i-1]?.shot_id === listeningShot.slice(5))?.shot_id }}</b>
        <b v-else-if="listeningShot === 'all'">{{ tx("合成预览全片") }}</b>
        <b v-else>{{ proposal ? tx("候选画面") : tx("本镜试听") }} · {{ listeningShot }}</b>
        <button class="btn" @click="modal?.close()">{{ tx("关闭") }}</button>
      </div>
      <video ref="auditionVideo" :loop="!!proposal || listeningShot.startsWith('join-')" v-if="auditionUrl" data-testid="audition-player" class="w-full max-h-[72vh] bg-black" :src="auditionUrl" controls autoplay playsinline controlslist="nodownload" />
      <div v-if="proposal" class="mt-3 flex justify-between items-center gap-2">
        <button class="btn" @click="modal?.close()">{{ tx("返回调整") }}</button>
        <button class="btn primary" data-testid="adopt-take" @click="adopt(proposal, listeningShot)">{{ tx("采用本镜") }}</button>
      </div>
    </dialog>
    <div class="grid md:grid-cols-[1fr_1.1fr]">
      <div class="min-w-0 p-4 space-y-3 bg-neutral-50">
        <MediaAsset :project="saved ? source.project_id : editor.master_id"
          :asset="saved ? source.assets[source.final].id : editor.master_asset" kind="final"
          :label="saved ? tx('已保存成片') + ' · V' + source.version : tx('实时预览') + ' · ' + cut.shot_id"
          :hide-download="!saved && (source.project_id !== editor.master_id || dirty)"
          class="shot-player" :revalidate="revalidate" @denied="emit('denied', $event)" v-slot="{ href }">
          <div class="grid place-items-center" style="background:#1e1e1e">
            <div class="aspect-[9/16] max-w-full overflow-hidden" style="height:var(--player-height)">
              <video ref="video" :src="href" data-testid="canvas-final" playsinline :style="preview"
                class="w-full h-full object-contain" @loadedmetadata="loaded" @click="play"
                @play="start" @pause="playing = false" @ended="ended" @error="error = tx('本机无法播放该成片')" />
            </div>
          </div>
        </MediaAsset>
        <div class="flex flex-wrap gap-2 items-center">
          <button class="btn" :disabled="!ready" @click="play">{{ playing ? tx("暂停") : tx("播放") }}</button>
          <button class="btn" :aria-label="tx('上一帧')" @click="select(frame-1)">−{{ tx("{0}f", [1]) }}</button>
          <button class="btn" :aria-label="tx('下一帧')" @click="select(frame+1)">+{{ tx("{0}f", [1]) }}</button>
          <label class="text-xs flex items-center gap-1"><input type="checkbox" v-model="loop" />{{ tx("单镜循环") }}</label>
          <span class="ml-auto font-mono text-xs">{{ at(frame) }} / {{ at(length) }}</span>
        </div>
        <input type="range" class="w-full" min="0" :max="length-1" step="1" :value="frame" data-testid="canvas-seek"
          :aria-label="tx('成片帧位置')" @input="select(Number(($event.target as HTMLInputElement).value))" />
        <SequencePanel v-if="canArrange"
          :sequence="sequence" :masters="masters" :index="index" :fps="fps" :undoable="!!history.length"
          :disabled="busy || !ready" @focusin="video?.pause()" @change="applySequence" @insert="insertShot" @move="moveShot"
          @undo="undoSequence" @preview="listen(undefined, $event)" />
      </div>
      <div class="p-5 min-w-0 space-y-4">
        <div class="flex gap-2 justify-between items-center flex-wrap">
          <h2 class="text-lg font-bold">{{ tx("逐镜精修") }} · {{ index + 1 }} / {{ cuts.length }} · {{ cut.shot_id }}</h2>
          <button v-if="source.project_id !== editor.master_id" class="btn" :disabled="busy" @click="switchMode">
            {{ saved ? tx("预览精修") : tx("查看已保存版") }}
          </button>
          <button v-if="!saved" class="btn" :aria-pressed="compare" @click="compare = !compare">
            {{ compare ? tx("返回效果") : tx("对比原片") }}
          </button>
        </div>
        <div class="space-y-1">
          <p class="font-mono text-xs text-gold-700">{{ at(cut.start_frame) }} – {{ at(cut.end_frame) }} · {{ tx("{0} 帧", [cut.end_frame - cut.start_frame]) }}</p>
          <p v-if="cut.transition" class="text-xs text-gold-700 font-medium" data-testid="transition-summary">
            {{ cut.shot_id }} → {{ cuts[index+1]?.shot_id }} · {{ transitionNames[cut.transition.effect] }} ·
            {{ tx("{0} 秒", [Number((cut.transition.frames / fps).toFixed(3))]) }} · {{ tx("{0} 帧", [cut.transition.frames]) }}
          </p>
          <p class="font-medium">{{ sceneLabel(cut.scene_summary) }}</p>
          <p class="text-neutral-600">{{ tx("脚本旁白") }} · {{ sections.map(s => s.script_narration).filter(Boolean).join(" / ") || "—" }}</p>
          <p class="text-xs text-neutral-500">{{ cut.source_id || txServer(cut.model || "") }} · {{ tx("原画布") }}
            <RouterLink class="underline" :to="'/projects/' + editor.original + '/canvas'">{{ editor.original }} ↗</RouterLink>
          </p>
        </div>
        <div v-if="editor.cues" class="flex gap-2 flex-wrap">
          <button v-if="editor.pictures_hash" class="btn" :aria-pressed="tab === 'takes'" data-testid="takes-tab" @click="tab = 'takes'">{{ tx("重新生成与替换") }}</button>
          <button class="btn" :aria-pressed="tab === 'dialogue'" data-testid="dialogue-tab" @click="tab = 'dialogue'">{{ tx("字幕与配音") }}</button>
          <button class="btn" :aria-pressed="tab === 'sound'" data-testid="sound-tab" @click="tab = 'sound'">{{ tx("配乐与音效") }}</button>
          <button class="btn" :aria-pressed="tab === 'picture'" data-testid="picture-tab" @click="tab = 'picture'">{{ tx("画面调整") }}</button>
        </div>
        <PicturePanel v-if="tab === 'takes'" :key="cut.shot_id + ':' + panelKey + ':' + saved"
          :photo="!!(editor.photo_origins ?? editor.photo_shots)?.includes(originId(cut))" :saved="saved" :original="editor.pictures?.[cut.shot_id]"
          :current="saved ? editor.pictures?.[cut.shot_id] : pictures[cut.shot_id]" :upload="media[cut.shot_id]"
          :disabled="!editor.editable || busy || !ready" :pending="listening" @focusin="video?.pause()"
          @generate="listen" @adopt="adopt" @reset="resetPicture" />
        <SoundPanel v-else-if="tab === 'sound'" :key="cut.shot_id + ':' + saved"
          :music="!!editor.music_hash" :gain="saved ? editor.soundtrack?.music_db ?? 0 : music"
          :muted="saved ? !!editor.soundtrack?.mute_music : muted" :effect="effectAt(cut)"
          :original="editor.soundtrack?.effects[cut.shot_id]" :frames="cut.end_frame-cut.start_frame" :fps="fps"
          :disabled="!editor.editable || saved || busy || !ready" :pending="listening" @focusin="video?.pause()"
          @level="setMusic" @edit="setEffect" @reset="setEffect(editor.soundtrack?.effects[cut.shot_id])"
          @recording="(file, take) => setEffect({ take, gain_db: 0, offset_frames: 0 }, file)"
          @listen="all => listen(undefined, all ? 'all' : cut.shot_id)" />
        <template v-else-if="tab === 'dialogue' && editor.cues">
          <CaptionStylePanel :current="styleAt(cut)" :original="editor.caption_styles?.[cut.shot_id]"
            :disabled="saved || !editor.editable || busy || !ready" :pending="listening"
            @focusin="video?.pause()" @edit="styleCaption" @preview="listen()" />
          <p class="text-xs">{{ tx("按全片秒数调时，只改本镜内的字幕。改时长固定起点，文字和旁白按原段编辑。") }}</p>
          <div v-for="section in sections" :key="section.shot_id" class="space-y-2">
            <b v-if="recut" class="font-mono text-xs">{{ at(section.start_frame) }} – {{ at(section.end_frame) }}</b>
            <DialoguePanel :section="section" :cut="cut" :times="saved ? editor.caption_times : times"
              :saved-times="editor.caption_times" @timing="(cue, ranges) => editTiming(section, cue, ranges)"
              :cues="editor.cues[section.shot_id]" :fps="fps"
              :current="saved ? editor.dialogue?.[section.shot_id] : dialogue[section.shot_id]" :original="editor.dialogue?.[section.shot_id]"
              :disabled="!editor.editable || saved || busy || !ready" :pending="listening"
              @focusin="video?.pause()" @edit="editVoice(section.shot_id, $event)" @reset="editVoice(section.shot_id, $event, true)"
              @recording="(file, digest) => replaceVoice(section.shot_id, file, digest)" @listen="listen()" @seek="select" />
          </div>
        </template>
        <fieldset v-else class="grid gap-3 border-y border-neutral-200 py-4" :disabled="!editor.editable || saved || busy || !ready">
          <label v-for="[key,label,min,max] in sliders" :key="key" class="grid grid-cols-[min(10em,34%)_1fr_3em] items-center gap-2 text-xs">
            {{ label }}
            <input type="range" class="min-w-0 w-full" :min="min" :max="max" :value="tune[key]" :data-testid="'tune-'+key"
              :disabled="(key === 'x' || key === 'y') && tune.zoom === 100"
              @input="update({ ...tune, [key]: Number(($event.target as HTMLInputElement).value) })" />
            <span class="text-right font-mono">{{ tune[key] }}%</span>
          </label>
          <div class="flex gap-4 text-xs">
            <button class="underline" @click="update({ ...initial })">{{ tx("本镜还原母版") }}</button>
            <button class="underline" @click="update({ ...(editor.adjustments[cut.shot_id] || initial) })">{{ tx("撤销本镜修改") }}</button>
          </div>
        </fieldset>
        <p v-if="tab === 'takes' && !saved" class="text-xs text-neutral-500">
          {{ tx("左侧显示母版。已采用的候选画面会在另存时写入成片。") }}
          <button v-if="pictures[cut.shot_id]" class="underline" :disabled="busy" @click="listen()">{{ tx("回看已采用画面") }}</button>
        </p>
        <p v-else-if="editor.cues && !saved" class="text-xs text-neutral-500">{{ tx("左侧播放母版并预览画面调整。字幕和声音请点「合成试听本镜」，改字不会自动配音。") }}</p>
        <p v-else-if="!editor.cues" class="text-xs text-neutral-500">{{ tx("按母版预览，颜色以导出为准。字幕和标识随画面缩放，请留意边缘。保留原声和镜头时长。") }}</p>
        <p v-if="!editor.editable" class="text-amber-700">{{ tx("本稿仅供对照，请从工单打开最新稿并核对简报。") }}</p>
        <p v-else-if="saved">{{ tx("正在播放已保存版。点击「预览精修」继续调整。") }}</p>
        <template v-else>
          <div class="flex flex-wrap items-center justify-between gap-2">
            <p class="text-xs">{{ arranged ? tx("已调整时间线") : musicChanged && !changed.length ? tx("全片配乐") : tx("本次修改") + " " + tx("{0} 个镜头", [changed.length]) }} · ¥0.00</p>
            <button class="btn primary" data-testid="save-edit" :disabled="busy || !ready || !dirty || !hasEdits || compare" @click="save">
              {{ busy && !listening ? tx("正在本机合成…") : tx("另存为") + ' V' + (source.version + 1) }}
            </button>
          </div>
          <p v-if="dirty && !hasEdits" class="text-xs">{{ tx("已全部还原，可从工单查看母版。") }}</p>
        </template>
        <p role="alert" v-if="error" class="text-amber-700">{{ error }}</p>
      </div>
    </div>
    <div class="space-y-3 p-4 border-t border-neutral-200">
      <p class="text-xs text-neutral-600">{{ tx("分镜") }} · {{ tx("{0} 个镜头", [cuts.length]) }} · {{ at(length) }} · {{ fps }} {{ tx("fps") }} · {{ canArrange ? tx("可拖动镜头排序。") : "" }}{{ tx("粉点标记本次修改，离开前请另存。") }}</p>
      <div class="grid gap-1 grid-cols-4 sm:grid-cols-7 lg:grid-cols-[repeat(14,minmax(0,1fr))]">
        <button v-for="(c,i) in cuts" :key="c.shot_id" class="tile relative" :title="sceneLabel(c.scene_summary, true)"
          :draggable="!!canArrange && !busy && ready" @dragstart="dragging=i" @dragend="dragging=-1"
          @dragover.prevent @drop.prevent="moveShot(dragging, i)"
          :data-testid="'canvas-shot-'+c.shot_id" :aria-current="c===cut" @click="select(c.start_frame)">
          <img draggable="false" class="aspect-[108/148] w-full bg-neutral-100 object-cover" :src="(!saved && posters[c.shot_id]) || thumbs[saved ? i : masters.findIndex(s => s.shot_id === originId(c))]" alt="" />
          <span class="text-xs font-mono">{{ c.shot_id }}</span>
          <small v-if="editor.pictures_hash" class="block text-[10px] font-mono">{{ tx("{0} 秒", [((c.end_frame-c.start_frame)/fps).toFixed(2)]) }}</small>
          <small v-if="c.transition" class="absolute bottom-10 inset-x-0 bg-black/80 text-amber-200 py-0.5 text-[10px]"
            :data-testid="'transition-'+c.shot_id">{{ transitionNames[c.transition.effect] }} {{ tx("{0}f", [c.transition.frames]) }}</small>
          <small v-if="styleAt(c)" :data-testid="'style-'+c.shot_id" class="absolute top-6 left-1 bg-black/80 text-amber-200 px-1 text-[10px]">{{ tx("字幕") }}</small>
          <small v-if="effectAt(c)" :data-testid="'effect-'+c.shot_id" class="absolute top-1 left-1 bg-black/80 text-amber-200 px-1 text-[10px]">{{ tx("音效") }}</small>
          <i v-if="changed.includes(c)" class="absolute top-1 right-1 bg-screen border border-white rounded-full w-3 h-3" />
        </button>
      </div>
    </div>
  </section>
</template>

<style scoped>
.shot-player { --player-height: min(46vh, 114vw); }
.shot-player :deep([role="status"]) { height: var(--player-height); }
.editor { overflow-wrap: anywhere; accent-color: #1e1e1e; }
.btn { @apply px-3 py-2 bg-white border border-neutral-200 text-xs hover:border-amber-500; }
.primary, .tile[aria-current=true], .btn[aria-pressed=true] { background: #1e1e1e; color: #fff; border-color: #1e1e1e; font-weight: 600; }
button:disabled { opacity: .45; cursor: not-allowed; }
.tile { @apply border-2 border-transparent min-w-0 pb-1 hover:border-amber-400; }
</style>
