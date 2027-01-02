<script setup lang="ts">
import { locale, tx, txServer } from "@/i18n";
import { nextTick, onMounted, ref } from "vue";
import { RouterLink, useRouter } from "vue-router";
import FilmShelf from "@/demo/FilmShelf.vue";
import { DEMO_MODE } from "@/demo/mode";
import { footage } from "@/components/oneclick/media";
import type { WebProjectSummary } from "@/types/web";
import { buildAuthorizedAssetUrl } from "@/api/webApi";
import CharacterCast from "@/components/home/CharacterCast.vue";
import EffectReel from "@/components/home/EffectReel.vue";
import FilmCurtain from "@/components/home/FilmCurtain.vue";
import LoopClip from "@/components/home/LoopClip.vue";
import ShowcaseReel from "@/components/home/ShowcaseReel.vue";
import ProjectStatusBadge from "@/components/workbench/ProjectStatusBadge.vue";
import { useWebProjectStore } from "@/stores/webProjectStore";
import { formatTime } from "@/utils/time";
import kettle from "@/assets/wall/kettle.webp";
import pour from "@/assets/wall/pour.webp";
import cup from "@/assets/wall/cup.webp";
import canvasZh from "@/assets/wall/canvas.webp";
import canvasEn from "@/assets/wall/canvas.en.webp";
import priceCard from "@/assets/wall/price-card.mp4";
import priceCardPoster from "@/assets/wall/price-card.webp";

const router = useRouter();
const store = useWebProjectStore();
const idea = ref("");
const ideaInput = ref<HTMLTextAreaElement>();

/** 带着想法（和主角）去新建页，费用相关的选项仍在那里确认。 */
function start(character = ""): void {
  const theme = idea.value.trim();
  void router.push({ name: "project-new", query: { ...(theme ? { theme } : {}), ...(character ? { character } : {}) } });
}
function openProject(project: WebProjectSummary) {
  const local = project.mode === "oneclick" && project.status === "planned";
  void router.push({ name: local ? "one-click-story" : "workbench", params: { id: project.id } });
}

function cover(project: WebProjectSummary) {
  return project.cover_url ? buildAuthorizedAssetUrl(project.cover_url)
    : project.oneclick_cover ? footage(project.oneclick_cover).image : "";
}

function onEnter(event: KeyboardEvent): void {
  if (event.isComposing) return; // 中文输入法选词时的回车
  event.preventDefault();
  start();
}
function useIdea(theme: string): void {
  idea.value = theme;
  ideaInput.value?.focus();
}

const starters = [tx("三十岁重新学游泳"), tx("深夜最后一班地铁"), tx("外婆的手擀面")];

onMounted(async () => {
  await store.loadProjects();
  if (DEMO_MODE && router.currentRoute.value.query.section === "works") {
    await nextTick();
    document.getElementById("works")?.scrollIntoView();
  }
});

function formatDate(iso: string): string {
  return formatTime(iso, { includeDate: true });
}

const MODE_LABELS: Record<string, string> = {
  oneclick: tx("一键成片"),
  vertical: tx("垂类快写"),
  creative: tx("通用创意"),
  reference: tx("模仿爆款"),
  baogai: tx("深度爆改"),
  rewrite: tx("换角度改写"),
};
</script>

<template>
  <div class="cinema overflow-x-clip pb-24">
    <section class="film flex min-h-[640px] flex-col overflow-hidden bg-white lg:min-h-[max(660px,calc(100vh-104px))]">
      <form class="relative w-full px-5 pb-8 pt-8 md:px-8 md:pb-10 md:pt-10" @submit.prevent="start()">
        <h1 :class="['font-serif font-medium text-ink', locale !== 'zh' ? 'max-w-[12ch] text-[clamp(52px,8.4vw,128px)] leading-[0.94] tracking-[-0.02em]' : 'text-[clamp(54px,11.6vw,190px)] leading-[0.98] tracking-[-0.07em] -ml-[0.04em]']">{{ tx("今天，") }}<wbr />{{ locale === "zh" ? "" : " " }}<span class="inline-block">{{ tx("拍点什么？") }}</span></h1>
        <div class="composer pointer-events-auto mt-6 md:mt-9 md:flex md:items-end md:gap-5">
          <div class="min-w-0 flex-1">
            <label for="idea" class="block text-sm text-neutral-600">{{ tx("写下一个想法，剧本、分镜、画面和配音都会为你备好。") }}</label>
            <textarea
              id="idea" ref="ideaInput" v-model="idea" rows="1" maxlength="2000" :placeholder="tx('一家开在海边的旧书店…')" data-testid="home-idea"
              class="mt-2 block min-h-[44px] w-full resize-none border-0 bg-transparent p-0 text-xl leading-8 text-ink [field-sizing:content] placeholder:text-neutral-400 focus:outline-none md:text-2xl md:leading-10"
              @keydown.enter.exact="onEnter"
            />
          </div>
          <div class="mt-4 flex flex-wrap items-center gap-2 md:mt-0 md:max-w-[48%] md:justify-end">
            <button v-if="!DEMO_MODE" type="button" data-testid="home-one-click" class="flex-auto border border-ink px-4 py-4 text-base font-medium hover:bg-neutral-100"
              @click="router.push({ name: 'one-click', state: { idea } })">{{ tx("一键成片") }}</button>
            <button type="submit" class="flex-auto border border-ink bg-ink px-6 py-4 text-base font-medium text-white hover:bg-black">{{ tx("开始创作") }}</button>
          </div>
        </div>
        <div class="pointer-events-auto mt-5 flex flex-wrap items-center gap-x-6 gap-y-2 text-sm text-ink">
          <button v-for="s in starters" :key="s" type="button" class="py-1 underline underline-offset-4 hover:no-underline" @click="useIdea(s)">{{ s }}</button>
        </div>
      </form>
      <FilmCurtain class="min-h-[220px] flex-1" />
    </section>

    <EffectReel class="pt-14 md:pt-20">
      <div class="band mb-8 flex flex-wrap items-end justify-between gap-x-8 gap-y-3 md:mb-10">
        <h2 class="title">{{ tx("选个效果，直接开拍") }}</h2>
        <RouterLink to="/effects" class="border-b border-gold-300 pb-0.5 text-white hover:text-gold-200">{{ tx("看全部效果") }}</RouterLink>
      </div>
    </EffectReel>

    <section id="works" class="band pt-20 md:pt-28">
      <div class="mb-8 flex flex-wrap items-end justify-between gap-4 md:mb-10">
        <h2 class="title">{{ tx("我的作品") }}</h2>
        <button
          v-if="!DEMO_MODE || store.error" type="button" :disabled="store.loading"
          class="border-b border-white/25 pb-0.5 text-sm text-slate-300 transition-colors hover:border-white hover:text-white"
          @click="store.loadProjects()"
        >{{ store.loading ? tx("刷新中...") : tx("刷新列表") }}</button>
      </div>

      <div v-if="store.error" class="mb-8 border-l-2 border-rose-400 bg-rose-950 px-4 py-3 text-sm text-rose-200">{{ txServer(store.error) }}</div>

      <div v-if="store.loading && store.projects.length === 0" class="grid grid-cols-2 gap-3 md:gap-5 lg:grid-cols-4">
        <div v-for="i in 4" :key="i" class="aspect-[3/4] animate-pulse bg-neutral-900" />
      </div>

      <p v-else-if="store.projects.length === 0" class="border-t border-white/15 pt-6 text-slate-300">{{ tx("第一支作品会出现在这里。在上面写下想法，或者选一支样片拍同款。") }}</p>

      <FilmShelf v-else-if="DEMO_MODE" :projects="store.projects" />
      <div v-else class="grid grid-cols-2 gap-x-3 gap-y-10 md:gap-x-5 lg:grid-cols-4">
        <article
          v-for="(proj, i) in store.projects" :key="proj.id"
          class="group flex min-w-0 cursor-pointer flex-col"
          @click="openProject(proj)"
        >
          <div class="sheen relative aspect-[3/4] overflow-hidden bg-neutral-900">
            <img
              v-if="cover(proj)" :src="cover(proj)" :alt="proj.title" loading="lazy"
              class="h-full w-full object-cover transition-transform duration-700 motion-safe:group-hover:scale-[1.05]"
            />
            <div v-else :style="{ background: `var(--s${i % 5})` }" class="satin-navy flex h-full items-end p-4 md:p-6">
              <span class="line-clamp-5 font-serif text-[22px] font-medium leading-[1.25] text-white md:text-[30px]">{{ proj.theme || proj.title }}</span>
            </div>
            <span v-if="proj.mode === 'oneclick' && proj.status === 'planned'" class="film absolute left-3 top-3 bg-white px-2 py-1 text-xs text-ink">{{ tx("样片草稿") }}</span>
            <ProjectStatusBadge v-else :status="proj.status" :queue="proj.queue" class="film absolute left-3 top-3" />
          </div>
          <div class="mt-4 flex flex-1 flex-col">
            <h3 v-if="cover(proj)" class="line-clamp-2 text-base font-semibold leading-6 text-white">{{ proj.title }}</h3>
            <p class="mt-1 truncate text-xs text-slate-400">{{ MODE_LABELS[proj.mode] || proj.mode }}</p>
            <p v-if="proj.error" class="mt-1 line-clamp-1 text-xs text-rose-300">{{ txServer(proj.error) }}</p>
            <div class="mt-auto flex flex-wrap items-center justify-between gap-x-3 gap-y-2 whitespace-nowrap pt-3 text-xs text-slate-400">
              <span>{{ formatDate(proj.created_at) }}</span>
              <div class="flex items-center gap-4" @click.stop>
                <span v-if="proj.status === 'interrupted'" class="text-amber-300">{{ tx("可续跑") }}</span>
                <button
                  v-if="proj.storyboard_id" type="button" class="border-b border-white/25 hover:border-white hover:text-white"
                  @click="router.push({ name: 'project-canvas', params: { id: proj.id } })"
                >{{ tx("画布") }}</button>
                <button
                  type="button" class="border-b border-gold-300 text-white"
                  @click="openProject(proj)"
                >{{ tx("打开") }}</button>
              </div>
            </div>
          </div>
        </article>
      </div>
    </section>

    <section class="band reveal grid gap-8 pt-24 md:pt-32 lg:grid-cols-[minmax(0,3fr)_minmax(0,8fr)] lg:gap-10">
      <div class="lg:sticky lg:top-16 lg:self-start">
        <h2 class="title">{{ tx("看中哪支，就拍哪支") }}</h2>
        <p class="mt-5 max-w-[34ch] leading-7 text-slate-300">{{ tx("三支样片都由这个工作台生成。点“拍同款”，把选题直接带进输入框。") }}</p>
      </div>
      <ShowcaseReel @use="useIdea" />
    </section>

    <CharacterCast class="band reveal pt-24 md:pt-32" @update:model-value="start($event)">
      <h2 class="title mb-8 md:mb-10">{{ tx("选一位主角开拍") }}</h2>
    </CharacterCast>

    <section class="band reveal grid gap-3 pt-24 md:gap-5 md:pt-32 lg:grid-cols-[minmax(0,8fr)_minmax(0,4fr)]">
      <RouterLink to="/tools" class="tile group min-h-[470px] md:min-h-[600px]">
        <div class="relative z-10 p-6 md:p-10">
          <h2 class="title">{{ tx("一张画布，管住每个镜头") }}</h2>
          <p class="mt-4 max-w-[36ch] leading-7 text-ink">{{ tx("主角、场景、道具和镜头连在一起，不满意就只重拍那一段。") }}</p>
        </div>
        <div v-if="locale === 'ru'" aria-hidden="true" class="board bg-slate-900 text-xs text-white">
          <div class="flex gap-4 bg-[#fff] px-4 py-3 text-ink">
            {{ tx("一杯手冲是怎么做出来的") }}
            <span class="film text-emerald-700">{{ tx("已完成") }}</span>
          </div>
          <div class="flex gap-6 p-5">
            <div v-for="(still, index) in [kettle, pour, cup]" :key="still" class="relative w-1/4">
              <div class="pb-2">{{ tx("镜头 {0}", [index + 1]) }}</div>
              <img :src="still" alt="" loading="lazy" class="aspect-[3/4] w-full border-2 border-white object-cover" />
              <span v-if="index < 2" class="absolute left-full top-1/2 w-6 border-t border-amber-200" />
            </div>
          </div>
        </div>
        <img v-else :src="locale === 'en' ? canvasEn : canvasZh" alt="" loading="lazy" class="board" />
      </RouterLink>
      <RouterLink to="/ecom/new" class="tile group flex flex-col">
        <LoopClip :src="priceCard" :poster="priceCardPoster" class="!h-[400px] shrink-0 object-[50%_72%] lg:!h-auto lg:min-h-0 lg:flex-1 lg:basis-0" />
        <div class="p-6 md:p-8">
          <h2 class="title !text-[30px]">{{ tx("商品图，变带货视频") }}</h2>
          <p class="mt-3 leading-7 text-slate-300">{{ tx("上传几张商品图，口播、卖点和价格卡一次做好。") }}</p>
        </div>
      </RouterLink>
    </section>
  </div>
</template>

<style scoped>
.band { margin-inline: auto; width: 100%; padding-inline: 20px; }
@media (min-width: 768px) { .band { padding-inline: 32px; } }
.title { font-family: theme("fontFamily.serif"); font-weight: 500; font-size: clamp(38px, 5.6vw, 84px); line-height: 1.02; letter-spacing: -0.05em; color: theme("colors.white"); text-wrap: balance; }
.title:lang(ru) { font-size: clamp(32px, 3.6vw, 54px); line-height: 1.08; letter-spacing: -0.03em; }
.composer { background: #fff; border: 1px solid theme("colors.ink"); padding: 18px 20px; transition: border-color 0.3s; }
.composer:focus-within { outline: 2px solid theme("colors.ink"); }
.tile { position: relative; overflow: hidden; background: theme("colors.screen"); }
.tile + .tile { background: #ececec; }
.board { position: absolute; left: 9%; top: 50%; width: 108%; max-width: none; transform: perspective(1400px) rotateX(24deg) rotateZ(-6deg); transform-origin: 0 0; transition: transform 1.2s cubic-bezier(0.22, 1, 0.36, 1); }
@media (hover: hover) { .tile:hover .board { transform: perspective(1400px) rotateX(12deg) rotateZ(-3deg) translateY(-6%); } }
.cinema :deep(.cast-row) { scrollbar-color: theme("colors.slate.700") transparent; }
/* 支持滚动动画的浏览器里，各区随滚动升起；其他浏览器直接显示 */
@supports (animation-timeline: view()) {
  @media (prefers-reduced-motion: no-preference) {
    .reveal { animation: surface linear both; animation-timeline: view(); animation-range: entry 0% entry 45%; }
  }
}
@keyframes surface { from { opacity: 0.15; transform: translateY(70px); } }
</style>
