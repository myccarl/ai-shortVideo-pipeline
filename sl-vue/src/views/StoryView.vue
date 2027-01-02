<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRouter } from "vue-router";
import { tx } from "@/i18n";
import { extractApiError } from "@/api/webApi";
import { getStory, saveVersion } from "@/api/oneClick";
import { duration, footage, makeDraft, sampleFor, secondsLabel, type Draft, type StoryProject } from "@/components/oneclick/story";
import { onReload } from "@/components/oneclick/reload";
import ShotEditor from "@/components/oneclick/ShotEditor.vue";
import StoryWriter from "@/components/oneclick/StoryWriter.vue";
import { pauseOnLeave, playOnHover } from "@/components/studio/studioTypes";
import "@/components/ecom/guided.css";

const router = useRouter();
const props = defineProps<{ id: string }>();
const story = ref<StoryProject>();
const version = ref(1);
const original = computed(() => story.value?.versions[version.value - 1]);
const draft = ref<Draft>();
const tab = ref<"script" | "boards" | "edit" | "preview">("script");
const index = ref(0);
const saving = ref(false);
const exporting = ref(false);
const error = ref("");
const preview = computed(() => tab.value === "preview");
const busy = computed(() => saving.value || exporting.value);
const dirty = computed(() => JSON.stringify(original.value) !== JSON.stringify(draft.value));
const sample = computed(() => story.value && !story.value.writing ? sampleFor(story.value) : undefined);
const receipt = computed(() => story.value?.writing?.[version.value]);
const language = computed(() => ({ zh: 0, en: 1, ru: 2 }[story.value?.locale ?? "zh"]));
const variant = computed(() => sample.value?.variants.findIndex(v => v.title[language.value] === draft.value?.title));
const total = computed(() => duration(draft.value?.shots ?? []));
const starts = computed(() => {
  let time = 0;
  return draft.value?.shots.map(s => {
    const at = time;
    time += s.seconds;
    return secondsLabel(at);
  });
});

let resume = onReload(props.id, () => ({
  version: version.value, count: story.value?.versions.length, index: index.value, tab: tab.value,
  edit: dirty.value ? draft.value : undefined,
}));
function openVersion(n: number) {
  version.value = n;
  const v = original.value!;
  draft.value = { ...v, shots: v.shots.map(shot => ({ ...shot })) };
  index.value = Math.min(index.value, draft.value.shots.length - 1);
  error.value = "";
}

watch(() => props.id, async id => {
  story.value = draft.value = undefined;
  index.value = 0;
  tab.value = "script";
  error.value = "";
  try {
    const result = await getStory(id);
    if (props.id !== id) return;
    if (!result.editable) {
      await router.replace({ name: "workbench", params: { id } });
      return;
    }
    story.value = result;
    openVersion(result.versions.length);
    if (resume && (resume.count === result.versions.length || (resume.edit && result.versions[resume.version - 1]))) {
      openVersion(resume.version);
      if (resume.edit) draft.value = resume.edit;
      index.value = resume.index;
      tab.value = resume.tab;
    }
    resume = undefined;
  } catch (e) {
    error.value = extractApiError(e, tx("加载失败，请重试"));
  }
}, { immediate: true });

function leave() {
  if (saving.value) return false;
  if (exporting.value) return window.confirm(tx("正在导出，离开将取消下载。确定离开吗？"));
  return !dirty.value || window.confirm(tx("放弃未保存的修改？"));
}
onBeforeRouteLeave(to => to.name === "login" || leave());
onBeforeRouteUpdate(leave);
watch(busy, (working, _, cleanup) => {
  if (!working) return;
  const warn = (event: BeforeUnloadEvent) => event.preventDefault();
  window.addEventListener("beforeunload", warn);
  cleanup(() => window.removeEventListener("beforeunload", warn));
});

function showPreview(i: number) {
  index.value = i;
  tab.value = "preview";
  nextTick(() => window.scrollTo(0, 0));
}
async function save(next: Draft, previewAfter = false) {
  if (!story.value || busy.value) return;
  saving.value = true;
  error.value = "";
  try {
    story.value = await saveVersion(story.value, next);
    openVersion(story.value.versions.length);
    if (previewAfter) showPreview(index.value);
    else tab.value = "script";
  } catch (e) {
    error.value = extractApiError(e, tx("保存失败，请重试"));
  } finally {
    saving.value = false;
  }
}
function alternative() {
  if (!story.value || !draft.value) return;
  const next = makeDraft(story.value, draft.value.ratio, false, total.value, variant.value === 0 ? 1 : 0);
  void save(next);
}
function openWritten(result: StoryProject) {
  story.value = result;
  index.value = 0;
  openVersion(result.versions.length);
  tab.value = "script";
  window.scrollTo(0, 0);
}
</script>

<template>
  <div :class="preview ? '-m-5 md:-m-8' : 'gv mx-auto max-w-[1376px] pb-10'">
    <p v-if="error" class="mb-4 bg-rose-50 px-4 py-3 text-rose-700" role="alert">{{ error }}</p>
    <div v-if="!story || !draft || !original">
      <RouterLink v-if="error" to="/one-click" class="underline">{{ tx("一键成片") }}</RouterLink>
      <span v-else>{{ tx("正在加载项目…") }}</span>
    </div>
    <template v-else>
      <div class="flex min-h-[68px] flex-wrap items-center gap-x-3 gap-y-2 border-b border-neutral-200 bg-white py-3 sm:gap-x-5" :class="{ 'px-4 max-lg:sticky max-lg:top-0 max-lg:z-20': preview }">
        <button v-if="preview" type="button" :disabled="busy" data-testid="back-script" @click="tab = 'script'">← {{ tx("剧本") }}</button>
        <RouterLink v-else to="/" class="text-sm">← {{ tx("我的作品") }}</RouterLink>
        <strong v-if="preview" class="min-w-0 flex-1 truncate text-base sm:text-lg" :title="draft.title">{{ draft.title }}</strong>
        <button v-else type="button" class="text-sm underline sm:hidden" :disabled="busy" @click="showPreview(index)">{{ tx("预览与精修") }}</button>
        <ol v-if="!preview" class="gv-steps max-sm:!hidden">
          <li data-past>{{ tx("一键成片") }}</li>
          <li aria-current="step">{{ tx("剧本与分镜") }}</li>
          <li><button type="button" :disabled="busy" @click="showPreview(index)">{{ tx("预览与精修") }}</button></li>
        </ol>
        <label class="ml-auto flex items-center gap-2 text-sm">
          <span class="max-md:sr-only">{{ tx("历史版本") }}</span>
          <select data-testid="story-versions" class="border border-ink p-1.5" :value="version" :disabled="busy || dirty"
            @change="openVersion(Number(($event.target as HTMLSelectElement).value))">
            <option v-for="(v,i) in story.versions" :key="i" :value="i+1">V{{ i+1 }}</option>
          </select>
        </label>
        <div v-if="dirty" class="flex flex-wrap items-center justify-end gap-3 max-md:w-full">
          <button type="button" :disabled="busy" class="text-xs underline sm:text-sm" @click="openVersion(version)">{{ tx("放弃修改") }}</button>
          <button type="button" :disabled="busy || !draft.title.trim()" class="bg-ink px-2.5 py-2 text-xs font-medium text-white disabled:opacity-50 sm:px-4 sm:text-sm"
            data-testid="save-version" @click="save(draft, preview)">{{ saving ? tx("正在保存…") : tx("另存新版本") }}</button>
        </div>
        <button v-else-if="version !== story.versions.length" type="button" class="border border-ink px-3 py-1.5 text-sm" :disabled="busy"
          data-testid="restore-version" @click="save(draft, preview)">{{ tx("将这版另存为最新版") }}</button>
      </div>
      <p v-if="dirty && version < story.versions.length" class="bg-amber-50 px-4 py-2 text-sm" role="status">
        {{ tx("正在编辑 V{0}，最新是 V{1}。另存将保留两个版本。", [version, story.versions.length]) }}
      </p>
      <ShotEditor v-if="preview" :key="version" :draft="draft" :original="original" :start="index"
        :inert="saving" @shot="index = $event" @exporting="exporting = $event" />
      <div v-else class="grid items-start gap-8 pt-8 lg:grid-cols-[minmax(0,1fr)_350px] lg:gap-12">
        <fieldset :disabled="saving" class="min-w-0">
          <div class="flex flex-wrap items-center gap-2 text-sm text-neutral-500">
            <span>{{ sample || story.writing ? tx("虚构故事") : tx("原文分镜") }}</span> ·
            <span>{{ tx("{0} 个镜头", [draft.shots.length]) }}</span> · {{ secondsLabel(total) }} · {{ draft.ratio }}
            <span v-if="draft.locked">· {{ tx("原文已锁定") }}</span>
          </div>
          <h1 v-if="tab !== 'edit'" class="mt-3 break-words" data-testid="story-title">{{ draft.title }}</h1>
          <input v-else v-model="draft.title" class="mt-3 w-full border p-3 text-2xl font-semibold" :aria-label="tx('标题')" maxlength="120" />
          <p v-if="sample && variant !== undefined && variant >= 0" class="mt-3 text-lg text-neutral-600">{{ sample.variants[variant].summary[language] }}</p>
          <p v-if="story.writing" class="mt-3 text-sm text-neutral-600">{{ tx("下方素材仅供预览，实际画面请看分镜描述。") }}</p>
          <div class="strip mt-6 flex gap-2 overflow-x-auto py-1">
            <button v-for="(shot,i) in draft.shots" :key="i" type="button" class="relative min-w-[82px] max-w-[160px] flex-1"
              :aria-label="tx('镜头 {0}', [i+1])" @click="showPreview(i)">
              <video :poster="footage(shot.media).image" :src="footage(shot.media).clip" muted loop playsinline preload="none"
                class="aspect-[3/4] w-full object-cover" @mouseenter="playOnHover" @mouseleave="pauseOnLeave" />
              <span class="absolute bottom-1 left-1 bg-black/70 px-1 py-0.5 text-xs text-white">{{ starts?.[i] }}</span>
            </button>
          </div>
          <div class="mt-6 flex flex-wrap gap-x-6 gap-y-2 border-b text-sm font-semibold">
            <button type="button" class="tab" :aria-pressed="tab === 'script'" @click="tab='script'">{{ tx("读完整故事") }}</button>
            <button type="button" class="tab" data-testid="view-boards" :aria-pressed="tab === 'boards'" @click="tab='boards'">{{ tx("查看分镜") }}</button>
            <button type="button" class="tab" data-testid="edit-story" :aria-pressed="tab === 'edit'" @click="tab='edit'">{{ tx("修改剧本") }}</button>
          </div>
          <div v-if="tab === 'script'" class="mt-5 space-y-3 whitespace-pre-wrap break-words text-lg leading-8" data-testid="story-script">
            <p v-if="!sample && !story.writing">{{ draft.shots.map(s => s.text).join("") }}</p>
            <template v-else><p v-for="(shot,i) in draft.shots" :key="i" :class="{'italic text-neutral-500': !shot.text}">{{ shot.text || shot.visual }}</p></template>
          </div>
          <div v-else>
            <button v-if="tab === 'edit' && draft.locked" type="button" class="mt-4 underline" @click="draft.locked = false">{{ tx("解锁并编辑副本") }}</button>
            <div v-for="(shot,i) in draft.shots" :key="i" class="grid grid-cols-[76px_minmax(0,1fr)] items-start gap-4 border-b py-4">
              <button type="button" class="relative" @click="showPreview(i)">
                <img :src="footage(shot.media).image" class="aspect-[3/4] w-full object-cover" :alt="tx('镜头 {0}',[i+1])" />
                <span class="absolute bottom-1 left-1 bg-black/70 px-1 text-xs text-white">#{{ i+1 }}</span>
              </button>
              <div>
                <small class="text-neutral-500">{{ starts?.[i] }} · {{ secondsLabel(shot.seconds) }}</small>
                <template v-if="tab === 'edit'">
                  <textarea v-model="shot.text" class="mt-1 block w-full border p-2 read-only:bg-neutral-50" rows="2" maxlength="2000"
                    :aria-label="tx('字幕')" :readonly="draft.locked" :placeholder="tx('字幕')" />
                  <input v-model="shot.visual" class="mt-2 w-full border p-2 text-sm" maxlength="2000" :aria-label="tx('画面描述')" :placeholder="tx('画面描述')" />
                </template>
                <button v-else type="button" class="block w-full whitespace-pre-wrap break-words text-left" @click="showPreview(i)">
                  <span>{{ shot.text || tx("无字幕") }}</span>
                  <span class="mt-1 block text-sm text-neutral-500">{{ shot.visual }}</span>
                </button>
              </div>
            </div>
          </div>
        </fieldset>
        <aside class="space-y-4 lg:sticky lg:top-4 lg:col-start-2 lg:row-start-1">
          <div v-if="story.writing" class="space-y-3 border border-ink p-5">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <h2>{{ tx("AI 编剧") }}</h2>
              <span v-if="receipt" class="text-sm" data-testid="writer-cost">
                {{ tx("本版估算 ¥{0}", [receipt.cost_cny.toFixed(4)]) }}
              </span>
            </div>
            <p class="max-h-24 overflow-auto whitespace-pre-wrap break-words text-sm">{{ story.topic }}</p>
            <StoryWriter :topic="story.topic" :locale="story.locale" :ratio="draft.ratio" :seconds="total"
              :revision="{ project_id: story.id, base: story.versions.length, source: version }"
              :disabled="dirty || busy" @written="openWritten" />
          </div>
          <div class="space-y-4 p-5" data-fill="local">
            <div class="flex items-baseline justify-between gap-2"><h2>{{ tx("本机样片") }}</h2><strong class="text-3xl">¥0</strong></div>
            <p>{{ tx("用工作台现有素材和字幕拼接，可下载静音视频。不会调用模型或扣费。") }}</p>
            <button type="button" class="gv-btn gv-main w-full" data-testid="preview-story" :disabled="busy" @click="showPreview(index)">{{ tx("预览与精修") }} →</button>
          </div>
          <div class="flex flex-wrap gap-3">
            <button v-if="sample" type="button" data-testid="alternative" class="gv-btn flex-1" :disabled="dirty || busy" @click="alternative">{{ tx("换个创意") }}</button>
            <RouterLink class="gv-btn flex-1" to="/one-click">{{ tx("新建故事") }}</RouterLink>
          </div>
          <p role="status" class="text-sm text-neutral-500">{{ dirty ? tx("有未保存的修改") : tx("已保存到「我的作品」") }}</p>
          <details v-if="story.reference" class="text-sm">
            <summary class="cursor-pointer">{{ tx("参考文案") }}</summary>
            <p class="mt-2 whitespace-pre-wrap break-words">{{ story.reference }}</p>
          </details>
          <div v-if="story.professional && !dirty && version === story.versions.length" class="space-y-2 border-t pt-4 text-sm">
            <RouterLink class="underline" :to="{ name:'workbench',params:{ id } }">{{ tx("转到专业工作台") }} →</RouterLink>
            <p class="text-neutral-500">{{ tx("仅带入最新剧本和分镜描述。选用方案后会按模型调整时长，可能产生费用。") }}</p>
          </div>
        </aside>
      </div>
    </template>
  </div>
</template>

<style scoped>
.tab { padding-block: 10px; color: var(--soft); border-bottom: 2px solid transparent; }
.tab[aria-pressed=true] { border-color: var(--s0); color: var(--ink); }
.strip button:hover { outline: 2px solid var(--s0); outline-offset: -2px; }
</style>
