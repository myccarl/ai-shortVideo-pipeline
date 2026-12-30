<script setup lang="ts">
import FilePicker from "@/components/FilePicker.vue";
import { computed, ref } from "vue";
import { encodeMedia, type Picture, type PictureUpload, type Proposal } from "@/api/commercial";
import { tx } from "@/i18n";

const props = defineProps<{
  photo: boolean; current?: Picture; original?: Picture; upload?: PictureUpload;
  disabled: boolean; saved: boolean; pending: boolean;
}>();
const emit = defineEmits<{ generate: [proposal: Proposal]; adopt: [proposal: Proposal]; reset: [value?: Picture] }>();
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
const canUse = computed(() => (!local.value || (upload.value && consent.value)) &&
  !(draft.value.motion === "still" && draft.value.zoom === 100 && draft.value.source === "original"));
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
  if (!file) return;
  reading.value = true;
  upload.value = undefined;
  draft.value.digest = "";
  try {
    if (file.size > 24 * 1024 * 1024 || !file.size) throw Error();
    const { data, digest } = await encodeMedia(new Uint8Array(await file.arrayBuffer()));
    draft.value.digest = digest;
    upload.value = { data, authorized: true };
    notice.value = file.name;
  } catch { notice.value = tx("请选取不超过 24 MiB 的有效文件。"); }
  finally { reading.value = false; }
}
function candidate() {
  const picture = { ...draft.value };
  if (picture.motion === "still") picture.amount = 0;
  return { picture, upload: upload.value };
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
          tx("使用 H.264 MP4 或 MOV。只取画面，片段需覆盖本镜时长。") }}</p>
        <label><input v-model="consent" data-testid="take-license" type="checkbox" />
          {{ tx("我确认替换画面在本工单内部制作许可范围内") }}</label>
        <FilePicker data-testid="take-file" class="max-w-full" @change="choose"
          :accept="draft.source === 'image' ? 'image/jpeg,image/png' : 'video/mp4,video/quicktime'" />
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
        <label v-if="key !== 'amount' || draft.motion !== 'still'" class="grid grid-cols-[min(10em,34%)_1fr_3em] gap-2 items-center">
          {{ label }}
          <input class="min-w-0 w-full" type="range" :data-testid="'take-'+key" :min="min" :max="max" v-model.number="draft[key]" />
          <span class="font-mono text-right">{{ draft[key] }}%</span>
        </label>
      </template>
      <p class="text-neutral-500">{{ tx("本机生成，保留字幕、标识和声音。可先预览，也可直接采用到草稿。") }}</p>
      <div class="flex flex-wrap gap-3 items-center">
        <button class="choice" data-testid="generate-take" :disabled="!canUse" @click="emit('generate', candidate())">
          {{ pending ? tx("正在生成本镜…") : tx("生成候选画面") }}
        </button>
        <button class="choice" data-testid="use-take" :disabled="!canUse" @click="emit('adopt', candidate())">{{ tx("直接采用") }}</button>
        <button class="underline" data-testid="undo-take" @click="emit('reset', original)">{{ tx("撤销换镜") }}</button>
        <button v-if="current" class="underline" @click="emit('reset')">{{ tx("恢复母版画面") }}</button>
      </div>
    </fieldset>
  </div>
</template>

<style scoped>
.choice { @apply border border-neutral-200 px-3 py-2 hover:border-amber-400; }
.choice[aria-pressed=true], [data-testid=generate-take] { color: #fff; background: #1e1e1e; border-color: #1e1e1e; }
button:disabled { opacity: .45; cursor: not-allowed; }
</style>
