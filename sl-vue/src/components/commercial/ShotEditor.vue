<script setup lang="ts">
import { computed, onScopeDispose, ref } from "vue";
import { useRouter } from "vue-router";
import PicturePanel from "./PicturePanel.vue";
import type { Picture, PictureUpload, Proposal } from "@/api/commercial";
import DialoguePanel from "./DialoguePanel.vue";
import { audition, type Changes, type Dialogue, refineVersion, getCanvasReceipt, type Adjustment, type Editor, type Version } from "@/api/commercial";
import { tx } from "@/i18n";
import { canvasRoute, clock, problem, sameUser } from "./labels";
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
const cuts = props.editor.shots;
const fps = props.editor.fps;
const length = cuts[cuts.length - 1].end_frame;
const frame = ref(0);
const index = computed(() => Math.max(0, cuts.findIndex(c => frame.value < c.end_frame)));
const cut = computed(() => cuts[index.value]);
const tune = computed(() => edits.value[cut.value.shot_id] ?? initial);
const video = ref<HTMLVideoElement>();
const playing = ref(false);
const loop = ref(true);
const compare = ref(false);
const busy = ref(false);
const error = ref("");
const saved = ref(props.source.project_id !== props.editor.master_id);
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
function adopt() {
  const item = proposal.value;
  const id = listeningShot.value;
  if (!item || !props.editor.editable || saved.value) return;
  pictures.value[id] = item.picture;
  if (item.upload) media.value[id] = item.upload;
  else delete media.value[id];
  const el = auditionVideo.value;
  if (el && el.readyState >= 2) {
    const canvas = document.createElement("canvas");
    canvas.width = 108; canvas.height = 148;
    canvas.getContext("2d")?.drawImage(el, 0, (el.videoHeight - el.videoWidth*148/108)/2,
      el.videoWidth, el.videoWidth*148/108, 0, 0, 108, 148);
    posters.value[id] = canvas.toDataURL("image/jpeg", .82);
  }
  compare.value = false;
  modal.value?.close();
}
function samePicture(a?: Picture, b?: Picture) {
  if (!a || !b) return a === b;
  return (Object.keys(a) as (keyof Picture)[]).every(key => a[key] === b[key]);
}
const dialogue = ref<Changes["dialogue"]>({ ...props.editor.dialogue });
const recordings = ref<Changes["recordings"]>({});
const auditionUrl = ref("");
const listening = ref(false);
const modal = ref<HTMLDialogElement>();
const controller = new AbortController();
const changes = computed(() => ({ dialogue: dialogue.value, recordings: recordings.value, pictures: pictures.value, media: media.value }));
const hasEdits = computed(() => !!(Object.keys(pictures.value).length || Object.keys(edits.value).length || Object.keys(dialogue.value).length));
function sameDialogue(a?: Dialogue, b?: Dialogue) {
  if (!a || !b) return a === b;
  return a.mute === b.mute && a.gain_db === b.gain_db && a.take === b.take &&
    Object.keys(a.captions).length === Object.keys(b.captions).length &&
    Object.keys(a.captions).every(k => a.captions[k] === b.captions[k]);
}
const changed = computed(() => cuts.filter(c => !equal(edits.value[c.shot_id], props.editor.adjustments[c.shot_id]) ||
  !samePicture(pictures.value[c.shot_id], props.editor.pictures?.[c.shot_id]) ||
  !sameDialogue(dialogue.value[c.shot_id], props.editor.dialogue?.[c.shot_id])));
function editVoice(value?: Dialogue, reset = false) {
  const id = cut.value.shot_id;
  if (reset || !value?.take) delete recordings.value[id];
  if (value && (value.gain_db || value.mute || value.take || Object.keys(value.captions).length)) dialogue.value[id] = value;
  else delete dialogue.value[id];
  error.value = "";
  compare.value = false;
}
function replaceVoice(file: Changes["recordings"][string], digest: string) {
  const id = cut.value.shot_id;
  recordings.value[id] = file;
  editVoice({ ...(dialogue.value[id] ?? { captions: {}, gain_db: 0 }), take: digest, mute: false });
}
function releaseAudition() {
  if (auditionUrl.value) URL.revokeObjectURL(auditionUrl.value);
  auditionUrl.value = "";
  proposal.value = undefined;
}
const listeningShot = ref("");
async function listen(candidate?: Proposal) {
  if (busy.value || saved.value || !props.editor.editable) return;
  video.value?.pause();
  listening.value = busy.value = true;
  listeningShot.value = cut.value.shot_id;
  error.value = "";
  try {
    const id = listeningShot.value;
    const request = { ...changes.value, pictures: { ...pictures.value }, media: { ...media.value } };
    if (candidate) {
      request.pictures[id] = candidate.picture;
      if (candidate.upload) request.media[id] = candidate.upload;
      else delete request.media[id];
    }
    const blob = await audition(props.source, props.editor, edits.value, id, request, controller.signal);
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
  frame.value = Math.max(0, Math.min(length - 1, n));
  // Seek inside the frame, including when its boundary is a repeating decimal.
  if (video.value && ready.value) video.value.currentTime = (frame.value + 0.1) / fps;
}
function select(n: number) {
  video.value?.pause();
  seek(n);
}
function switchMode() {
  video.value?.pause();
  ready.value = compare.value = false;
  saved.value = !saved.value;
}
let tick = 0;
function sync() {
  const el = video.value;
  if (!el || el.paused) return;
  const n = Math.floor(el.currentTime * fps + 1e-5);
  if (loop.value && n >= cut.value.end_frame) seek(cut.value.start_frame);
  else frame.value = Math.min(length - 1, n);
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
  }
}
function play() {
  if (playing.value) video.value?.pause();
  else {
    if (frame.value === length - 1) seek(loop.value ? cut.value.start_frame : 0);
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
  canvas.width = 108;
  canvas.height = 148;
  const ctx = canvas.getContext("2d");
  if (!ctx || !video.value) return;
  let n = 0;
  const next = () => { sample.currentTime = (cuts[n].start_frame + cuts[n].end_frame) / (2 * fps); };
  sample.onloadedmetadata = next;
  sample.onseeked = () => {
    const height = sample.videoWidth * canvas.height / canvas.width;
    ctx.drawImage(sample, 0, (sample.videoHeight - height) / 2, sample.videoWidth, height, 0, 0, canvas.width, canvas.height);
    thumbs.value.push(canvas.toDataURL("image/jpeg", .8));
    if (++n < cuts.length) next();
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
  if (busy.value || !changed.value.length || !props.editor.editable || saved.value || !ready.value) return;
  video.value?.pause();
  busy.value = true;
  error.value = "";
  const id = crypto.randomUUID();
  const { source, editor } = props;
  try {
    const result = await refineVersion(source, editor, edits.value, id, changes.value);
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
        <b>{{ proposal ? tx("候选画面") : tx("本镜试听") }} · {{ listeningShot }}</b>
        <button class="btn" @click="modal?.close()">{{ tx("关闭") }}</button>
      </div>
      <video ref="auditionVideo" :loop="!!proposal" v-if="auditionUrl" data-testid="audition-player" class="w-full max-h-[72vh] bg-black" :src="auditionUrl" controls autoplay playsinline controlslist="nodownload" />
      <div v-if="proposal" class="mt-3 flex justify-between items-center gap-2">
        <button class="btn" @click="modal?.close()">{{ tx("返回调整") }}</button>
        <button class="btn primary" data-testid="adopt-take" @click="adopt">{{ tx("采用本镜") }}</button>
      </div>
    </dialog>
    <div class="grid md:grid-cols-[1fr_1.1fr]">
      <div class="min-w-0 p-4 space-y-3 bg-neutral-50">
        <MediaAsset :project="saved ? source.project_id : editor.master_id"
          :asset="saved ? source.assets[source.final].id : editor.master_asset" kind="final"
          :label="saved ? tx('已保存成片') + ' · V' + source.version : tx('实时预览') + ' · ' + cut.shot_id"
          :hide-download="!saved && (source.project_id !== editor.master_id || !!changed.length)"
          :revalidate="revalidate" @denied="emit('denied', $event)" v-slot="{ href }">
          <div class="grid place-items-center" style="background:#060c15">
            <div class="aspect-[9/16] max-w-full overflow-hidden" style="height:min(46vh, 114vw)">
              <video ref="video" :src="href" data-testid="canvas-final" playsinline :style="preview"
                class="w-full h-full object-contain" @loadedmetadata="loaded" @click="play"
                @play="start" @pause="playing = false" @ended="ended" @error="error = tx('本机无法播放该成片')" />
            </div>
          </div>
        </MediaAsset>
        <div class="flex flex-wrap gap-2 items-center">
          <button class="btn" :disabled="!ready" @click="play">{{ playing ? tx("暂停") : tx("播放") }}</button>
          <button class="btn" :aria-label="tx('上一帧')" @click="select(frame-1)">−1f</button>
          <button class="btn" :aria-label="tx('下一帧')" @click="select(frame+1)">+1f</button>
          <label class="text-xs flex items-center gap-1"><input type="checkbox" v-model="loop" />{{ tx("单镜循环") }}</label>
          <span class="ml-auto font-mono text-xs">{{ at(frame) }} / {{ at(length) }}</span>
        </div>
        <input type="range" class="w-full" min="0" :max="length-1" step="1" :value="frame" data-testid="canvas-seek"
          :aria-label="tx('成片帧位置')" @input="select(Number(($event.target as HTMLInputElement).value))" />
      </div>
      <div class="p-5 min-w-0 space-y-4">
        <div class="flex gap-2 justify-between items-center flex-wrap">
          <h2 class="text-lg font-bold">{{ tx("逐镜精修") }} · {{ cut.shot_id }} / {{ cuts.length }}</h2>
          <button v-if="source.project_id !== editor.master_id" class="btn" :disabled="busy" @click="switchMode">
            {{ saved ? tx("预览精修") : tx("查看已保存版") }}
          </button>
          <button v-if="!saved" class="btn" :aria-pressed="compare" @click="compare = !compare">
            {{ compare ? tx("返回效果") : tx("对比原片") }}
          </button>
        </div>
        <div class="space-y-1">
          <p class="font-mono text-xs text-gold-700">{{ at(cut.start_frame) }} – {{ at(cut.end_frame) }} · {{ cut.end_frame - cut.start_frame }} {{ tx("帧") }}</p>
          <p class="font-medium">{{ cut.scene_summary }}</p>
          <p class="text-neutral-600">{{ tx("脚本旁白") }} · {{ cut.script_narration || "—" }}</p>
          <p class="text-xs text-neutral-500">{{ cut.source_id || cut.model }} · {{ tx("原画布") }}
            <RouterLink class="underline" :to="'/projects/' + editor.original + '/canvas'">{{ editor.original }} ↗</RouterLink>
          </p>
        </div>
        <div v-if="editor.cues" class="flex gap-2 flex-wrap">
          <button v-if="editor.pictures_hash" class="btn" :aria-pressed="tab === 'takes'" data-testid="takes-tab" @click="tab = 'takes'">{{ tx("重新生成与替换") }}</button>
          <button class="btn" :aria-pressed="tab === 'dialogue'" data-testid="dialogue-tab" @click="tab = 'dialogue'">{{ tx("字幕与配音") }}</button>
          <button class="btn" :aria-pressed="tab === 'picture'" data-testid="picture-tab" @click="tab = 'picture'">{{ tx("画面调整") }}</button>
        </div>
        <PicturePanel v-if="tab === 'takes'" :key="cut.shot_id + ':' + panelKey + ':' + saved"
          :photo="!!editor.photo_shots?.includes(cut.shot_id)" :saved="saved" :original="editor.pictures?.[cut.shot_id]"
          :current="saved ? editor.pictures?.[cut.shot_id] : pictures[cut.shot_id]" :upload="media[cut.shot_id]"
          :disabled="!editor.editable || busy || !ready" :pending="listening" @focusin="video?.pause()"
          @generate="listen" @reset="resetPicture" />
        <DialoguePanel v-else-if="tab === 'dialogue' && editor.cues" :key="cut.shot_id" :cues="editor.cues[cut.shot_id]" :fps="fps"
          :current="saved ? editor.dialogue?.[cut.shot_id] : dialogue[cut.shot_id]" :original="editor.dialogue?.[cut.shot_id]"
          :disabled="!editor.editable || saved || busy || !ready" :pending="listening"
          @focusin="video?.pause()" @edit="editVoice" @reset="editVoice($event, true)" @recording="replaceVoice" @listen="listen" @seek="select" />
        <fieldset v-else class="grid gap-3 border-y border-neutral-200 py-4" :disabled="!editor.editable || saved || busy || !ready">
          <label v-for="[key,label,min,max] in sliders" :key="key" class="grid grid-cols-[5em_1fr_3em] items-center gap-2 text-xs">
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
            <p class="text-xs">{{ tx("本次修改") }} {{ changed.length }} {{ tx("镜") }} · ¥0.00</p>
            <button class="btn primary" data-testid="save-edit" :disabled="busy || !ready || !changed.length || !hasEdits || compare" @click="save">
              {{ busy && !listening ? tx("正在本机合成…") : tx("另存为") + ' V' + (source.version + 1) }}
            </button>
          </div>
          <p v-if="changed.length && !hasEdits" class="text-xs">{{ tx("已全部还原，可从工单查看母版。") }}</p>
        </template>
        <p role="alert" v-if="error" class="text-amber-700">{{ error }}</p>
      </div>
    </div>
    <div class="space-y-3 p-4 border-t border-neutral-200">
      <p class="text-xs text-neutral-600">{{ tx("分镜") }} · {{ cuts.length }} {{ tx("镜") }} · {{ fps }} fps · {{ tx("金点标记本次修改，离开前请另存。") }}</p>
      <div class="grid gap-1 grid-cols-7 lg:grid-cols-[repeat(14,minmax(0,1fr))]">
        <button v-for="(c,i) in cuts" :key="c.shot_id" class="tile relative" :title="c.scene_summary"
          :data-testid="'canvas-shot-'+c.shot_id" :aria-current="c===cut" @click="select(c.start_frame)">
          <img class="aspect-[108/148] w-full bg-neutral-100 object-cover" :src="(!saved && posters[c.shot_id]) || thumbs[i]" alt="" />
          <span class="text-xs font-mono">{{ c.shot_id }}</span>
          <i v-if="changed.includes(c)" class="absolute top-1 right-1 bg-amber-400 border border-white rounded-full w-3 h-3" />
        </button>
      </div>
    </div>
  </section>
</template>

<style scoped>
.editor { overflow-wrap: anywhere; accent-color: #a66c12; }
.btn { @apply px-3 py-2 bg-white border border-neutral-200 text-xs hover:border-amber-500; }
.primary, .tile[aria-current=true], .btn[aria-pressed=true] { background: #eac475; color: #17120a; border-color: #eac475; font-weight: 600; }
button:disabled { opacity: .45; cursor: not-allowed; }
.tile { @apply border-2 border-transparent min-w-0 pb-1 hover:border-amber-400; }
</style>
