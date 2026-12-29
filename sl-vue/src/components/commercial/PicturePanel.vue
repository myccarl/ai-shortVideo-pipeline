<script setup lang="ts">
import { computed, ref, onScopeDispose } from "vue";
import type { Picture, PictureUpload, Proposal } from "@/api/commercial";
import { tx } from "@/i18n";

const props = defineProps<{
  photo: boolean; current?: Picture; original?: Picture; upload?: PictureUpload;
  disabled: boolean; saved: boolean; pending: boolean;
}>();
const emit = defineEmits<{ generate: [proposal: Proposal]; reset: [value?: Picture] }>();
const motions = { push: tx("缓推"), pull: tx("拉远"), left: tx("左移"), right: tx("右移"), still: tx("固定机位") };
const names = { photo: tx("本镜原图"), original: tx("本镜原视频"), image: tx("替换图片"), video: tx("替换视频") };
const draft = ref<Picture>(props.current ? { ...props.current } : {
  source: props.photo ? "photo" : "original", motion: "push", zoom: 100, amount: 6, x: 0, y: 0, start_ms: 0, digest: "",
});
const sliders = [
  ["zoom", tx("基础缩放"), 100, 135], ["amount", tx("运镜幅度"), 1, 25],
  ["x", tx("水平取景"), -100, 100], ["y", tx("垂直取景"), -100, 100],
] as const;
const local = computed(() => draft.value.source === "image" || draft.value.source === "video");
const upload = ref(props.upload);
const consent = ref(false);
const reading = ref(false);
const notice = ref("");
let disposed = false;
onScopeDispose(() => { disposed = true; });
function clearFile() {
  draft.value.digest = "";
  draft.value.start_ms = 0;
  draft.value.motion = local.value ? "still" : "push";
  notice.value = "";
  consent.value = false;
  upload.value = undefined;
}
async function choose(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = "";
  if (!file || !consent.value) return;
  reading.value = true;
  upload.value = undefined;
  draft.value.digest = "";
  try {
    if (file.size > 24 * 1024 * 1024 || !file.size) throw Error();
    const bytes = new Uint8Array(await file.arrayBuffer());
    const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
    if (disposed) return;
    let raw = "";
    for (let i = 0; i < bytes.length; i += 16384) raw += String.fromCharCode(...bytes.subarray(i, i + 16384));
    draft.value.digest = Array.from(hash, b => b.toString(16).padStart(2, "0")).join("");
    upload.value = { data: btoa(raw), authorized: true };
    notice.value = file.name;
  } catch { notice.value = tx("请选取不超过 24 MiB 的有效文件。"); }
  finally { reading.value = false; }
}
function generate() {
  const picture = { ...draft.value };
  if (picture.motion === "still") picture.amount = 0;
  emit("generate", { picture, upload: upload.value });
}
</script>

<template>
  <div class="text-xs space-y-3">
    <p v-if="current" class="text-gold-700" data-testid="take-summary">
      {{ tx("已采用") }} · {{ names[current.source] }} · {{ motions[current.motion] }} · {{ current.zoom }}%
      <span v-if="current.amount">+ {{ current.amount }}%</span>
    </p>
    <p v-else>{{ tx("当前使用母版画面") }}</p>
    <fieldset v-if="!saved" :disabled="disabled || reading" class="grid gap-3">
      <label class="flex items-center gap-3">
        {{ tx("画面来源") }}
        <select class="flex-1 border border-neutral-200 bg-white p-2" v-model="draft.source" data-testid="take-source" @change="clearFile">
          <option v-if="photo" value="photo">{{ names.photo }}</option>
          <option value="original">{{ names.original }}</option>
          <option value="image">{{ names.image }}</option>
          <option value="video">{{ names.video }}</option>
        </select>
      </label>
      <div v-if="local" class="grid gap-2">
        <p>{{ draft.source === 'image' ? tx("使用 JPG 或 PNG 图片，按画幅居中裁切。") :
          tx("使用正向恒帧率 H.264 MP4。只取画面，片段需覆盖本镜时长。") }}</p>
        <label><input v-model="consent" data-testid="take-license" type="checkbox" />
          {{ tx("我确认替换画面在本工单内部制作许可范围内") }}</label>
        <input data-testid="take-file" class="max-w-full" :disabled="!consent" type="file" @change="choose"
          :accept="draft.source === 'image' ? 'image/jpeg,image/png' : 'video/mp4'" />
        <p v-if="notice">{{ notice }}</p>
        <label v-if="draft.source === 'video'">{{ tx("入点（毫秒）") }}
          <input type="number" class="border border-neutral-200 bg-white w-24 p-1" min="0" max="600000" step="1" v-model.number="draft.start_ms" />
        </label>
      </div>
      <div class="flex flex-wrap gap-1">
        <button v-for="(label, mode) in motions" type="button" class="choice" :key="mode" :data-testid="'take-'+mode"
          :aria-pressed="draft.motion === mode" @click="draft.motion = mode; draft.amount ||= 6">{{ label }}</button>
      </div>
      <template v-for="[key,label,min,max] in sliders" :key="key">
        <label v-if="key !== 'amount' || draft.motion !== 'still'" class="grid grid-cols-[5em_1fr_3em] gap-2 items-center">
          {{ label }}
          <input class="min-w-0 w-full" type="range" :data-testid="'take-'+key" :min="min" :max="max" v-model.number="draft[key]" />
          <span class="font-mono text-right">{{ draft[key] }}%</span>
        </label>
      </template>
      <p class="text-neutral-500">{{ tx("本机生成，保留字幕、标识和声音。预览后点「采用本镜」，再另存新版。") }}</p>
      <div class="flex flex-wrap gap-3 items-center">
        <button class="choice" data-testid="generate-take" :disabled="(local && (!upload || !consent)) ||
          (draft.motion === 'still' && draft.zoom === 100 && draft.source === 'original')" @click="generate">
          {{ pending ? tx("正在生成本镜…") : tx("生成候选画面") }}
        </button>
        <button class="underline" @click="emit('reset', original)">{{ tx("撤销换镜") }}</button>
        <button v-if="current" class="underline" @click="emit('reset')">{{ tx("恢复母版画面") }}</button>
      </div>
    </fieldset>
  </div>
</template>

<style scoped>
.choice { @apply border border-neutral-200 px-3 py-2 hover:border-amber-400; }
.choice[aria-pressed=true], [data-testid=generate-take] { color: #17120a; background: #eac475; border-color: #eac475; }
button:disabled { opacity: .45; cursor: not-allowed; }
</style>
