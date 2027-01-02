<script setup lang="ts">
import { computed, reactive, ref } from "vue";
import { useRouter } from "vue-router";
import { locale, tx } from "@/i18n";
import { createStory } from "@/api/oneClick";
import { extractApiError } from "@/api/webApi";
import FilmCurtain from "@/components/home/FilmCurtain.vue";
import StoryWriter from "@/components/oneclick/StoryWriter.vue";
import { stories } from "@/components/oneclick/stories";
import { onReload } from "@/components/oneclick/reload";
import { makeDraft, ratios, sampleFor, secondsLabel, type Brief, type Draft, type StoryProject } from "@/components/oneclick/story";

const router = useRouter();
const modes = { idea: tx("一句话创作"), copy: tx("已有文案"), reference: tx("参考创作") };
const examples = [tx("大理的咖啡馆"), tx("城市的第一场雪"), tx("雨夜的一通电话")];
const lang = { zh: 0, en: 1, ru: 2 }[locale];
const state = reactive({
  mode: "idea" as Brief["mode"], example: 0, idea: (history.state?.idea || null) as string | null,
  copy: "", reference: "", text: "", locked: true, duration: 0, ratio: ratios[0] as Draft["ratio"],
});
const saved = onReload("new", () => state);
if (saved) Object.assign(state, saved);
const submitting = ref(false);
const error = ref("");
const input = ref<HTMLTextAreaElement>();
const topic = computed({
  get: () => state.mode === "idea" ? state.idea ?? stories[state.example].topic[lang]
    : state.mode === "copy" ? state.copy : state.text,
  set: (value: string) => {
    if (state.mode === "idea") state.idea = value;
    else if (state.mode === "copy") state.copy = value;
    else state.text = value;
  },
});
const brief = computed<Brief>(() => ({
  mode: state.mode, topic: topic.value, locale,
  reference: state.mode === "reference" ? state.reference : "",
}));
const sample = computed(() => sampleFor(brief.value));
const hint = computed(() => {
  if (sample.value) return tx("免费样稿有两个版本。也可以让 AI 根据这句话另写一个故事。");
  if (state.mode === "idea") return tx("免费试剪沿用原文。AI 编剧会根据想法写出故事和分镜，写稿前需确认费用。");
  if (state.mode === "reference") return tx("按参考稿的分行和长短安排镜头，只使用你自己的文字做字幕。");
  return tx("按原文分镜，使用工作台素材试剪。自定义内容不会自动扩写。");
});
const canStart = computed(() => !!topic.value.trim() && (state.mode !== "reference" || !!state.reference.trim()));
function pick(i: number) {
  state.example = i;
  state.idea = null;
  input.value?.focus();
}
function onEnter(e: KeyboardEvent) {
  if (state.mode !== "idea" || e.isComposing) return;
  e.preventDefault();
  void start();
}
function openStory(story: StoryProject) {
  return router.push({ name: "one-click-story", params: { id: story.id } });
}
async function start() {
  if (!canStart.value || submitting.value) return;
  error.value = "";
  submitting.value = true;
  try {
    const draft = makeDraft(brief.value, state.ratio, state.locked, state.duration);
    const story = await createStory(brief.value, draft);
    await openStory(story);
  } catch (e) {
    error.value = extractApiError(e, tx("保存失败，请重试"));
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <div class="flex min-h-[calc(100dvh-64px)] flex-col -m-5 md:-m-8">
    <section class="px-5 py-8 md:p-8 md:py-10">
      <div class="mb-4 flex flex-wrap items-center gap-x-3 gap-y-2 text-sm font-medium">
        <span class="bg-ink px-3 py-1 text-white">{{ tx("一键成片") }}</span>
        <span>{{ tx("故事短片") }}</span>
        <span v-if="state.mode !== 'idea'" class="ml-auto flex items-center gap-2 text-xs"><i class="h-2 w-2 rounded-full bg-emerald-600" />{{ tx("本机剪辑 · 免费") }}</span>
      </div>
      <h1 class="headline font-serif">{{ tx("今天，") }}<wbr />{{ locale === "zh" ? "" : " " }}<span class="inline-block">{{ tx("拍点什么？") }}</span></h1>
      <form class="mt-7 border border-ink px-4 py-4 focus-within:outline focus-within:outline-1 md:mt-10 md:p-5" @submit.prevent="start">
        <fieldset :disabled="submitting" class="flex min-w-0 flex-col gap-4 lg:flex-row lg:items-end lg:gap-6">
          <div class="flex min-w-0 flex-1 flex-col gap-3">
            <div class="flex flex-wrap items-center justify-between gap-3">
              <div class="flex flex-wrap gap-x-4 gap-y-2 text-sm font-semibold md:gap-6">
                <button v-for="(label, key) in modes" :key="key" :data-testid="'mode-' + key" type="button"
                  class="border-b-2 border-transparent pb-1 text-neutral-500" :aria-pressed="state.mode === key"
                  @click="state.mode = key; error = ''">{{ label }}</button>
              </div>
              <div class="flex flex-wrap gap-4 text-sm">
                <label>{{ tx("时长") }}
                  <select v-model="state.duration" data-testid="story-duration">
                    <option :value="0">{{ tx("智能时长") }}</option>
                    <option v-for="d in [30,45,60]" :key="d" :value="d">{{ secondsLabel(d) }}</option>
                  </select>
                </label>
                <label>{{ tx("画幅") }}
                  <select v-model="state.ratio" data-testid="story-ratio">
                    <option v-for="r in ratios" :key="r">{{ r }}</option>
                  </select>
                </label>
              </div>
            </div>
            <textarea v-if="state.mode === 'reference'" v-model="state.reference" data-testid="story-reference" rows="3" maxlength="2000"
              class="w-full border-b border-neutral-200 pb-2" :aria-label="tx('参考文案')" :placeholder="tx('粘贴参考文案，每行代表一个镜头')" />
            <div class="flex items-start gap-2">
              <textarea ref="input" v-model="topic" data-testid="story-topic" maxlength="2000" :rows="state.mode === 'idea' ? 1 : 4"
                class="min-h-10 flex-1 resize-none text-xl leading-8 outline-none [field-sizing:content] md:text-2xl md:leading-10"
                :aria-label="modes[state.mode]" :placeholder="state.mode === 'idea' ? tx('一家开在海边的旧书店…') : tx('把自己的文案粘贴在这里')"
                @keydown.enter.exact="onEnter" />
              <button v-if="topic" type="button" :aria-label="tx('清空')" class="h-10 w-8 text-xl text-neutral-500" @click="topic = ''; input?.focus()">×</button>
            </div>
            <label v-if="state.mode === 'copy'" class="flex items-center gap-2 text-sm">
              <input v-model="state.locked" type="checkbox" />{{ tx("锁定原文，只安排分镜") }}
            </label>
          </div>
          <div class="flex flex-col gap-2 sm:flex-row lg:max-w-[43%] lg:max-xl:flex-col xl:flex-wrap xl:justify-end">
            <button type="submit" data-testid="story-start" :disabled="!canStart || submitting"
              class="min-h-14 border border-ink px-5 py-3 font-semibold disabled:opacity-40"
              :class="state.mode === 'idea' ? 'hover:bg-neutral-100' : 'bg-ink text-white hover:bg-black'">
              {{ submitting ? tx("正在保存…") : state.mode !== 'idea' ? tx("开始创作") : sample ? tx("免费样稿") : tx("免费试剪") }}
            </button>
            <StoryWriter v-if="state.mode === 'idea'" :topic="topic" :locale="locale" :seconds="state.duration"
              :ratio="state.ratio" :disabled="!canStart || submitting" @written="openStory" />
          </div>
        </fieldset>
      </form>
      <p v-if="error" role="alert" class="mt-3 text-rose-700">{{ error }}</p>
      <div v-if="state.mode === 'idea'" class="mt-4 flex flex-wrap gap-x-6 gap-y-2 text-sm">
        <button v-for="(name,i) in examples" :key="name" type="button" class="py-1 underline underline-offset-4"
          :data-testid="'story-' + stories[i].key" @click="pick(i)">{{ name }}</button>
      </div>
      <p class="mt-4 text-sm text-neutral-500">{{ hint }} {{ tx("草稿将保存到当前工作区的「我的作品」。") }}</p>
    </section>
    <FilmCurtain class="min-h-[240px] flex-1" />
  </div>
</template>

<style scoped>
.headline { font-weight: 500; font-size: clamp(46px, 11.6vw, 178px); letter-spacing: -0.07em; line-height: 0.98; }
.headline:not(:lang(zh)) { max-width: 13ch; font-size: clamp(42px, 7.6vw, 106px); letter-spacing: -0.035em; line-height: 1; }
button[aria-pressed=true] { border-color: var(--s0); color: #1e1e1e; }
textarea { min-width: 0; max-height: 40vh; }
select { cursor: pointer; }
</style>
