<script setup lang="ts">
import { tx, txServer } from "@/i18n";
import { onMounted, ref } from "vue";
import { RouterLink, useRouter } from "vue-router";
import { buildAuthorizedAssetUrl } from "@/api/webApi";
import CharacterCast from "@/components/home/CharacterCast.vue";
import ShowcaseReel from "@/components/home/ShowcaseReel.vue";
import ProjectStatusBadge from "@/components/workbench/ProjectStatusBadge.vue";
import { useWebProjectStore } from "@/stores/webProjectStore";
import { formatTime } from "@/utils/time";

const router = useRouter();
const store = useWebProjectStore();
const idea = ref("");
const ideaInput = ref<HTMLTextAreaElement>();

/** 带着想法（和主角）去新建页，费用相关的选项仍在那里确认。 */
function start(character = ""): void {
  const theme = idea.value.trim();
  void router.push({ name: "project-new", query: { ...(theme ? { theme } : {}), ...(character ? { character } : {}) } });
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
function followLight(event: PointerEvent): void {
  const el = event.currentTarget as HTMLElement;
  const box = el.getBoundingClientRect();
  el.style.setProperty("--light-x", `${event.clientX - box.left}px`);
  el.style.setProperty("--light-y", `${event.clientY - box.top}px`);
}

onMounted(() => {
  void store.loadProjects();
});

function formatDate(iso: string): string {
  return formatTime(iso, { includeDate: true });
}

const MODE_LABELS: Record<string, string> = {
  vertical: tx("垂类快写"),
  creative: tx("通用创意"),
  reference: tx("模仿爆款"),
  baogai: tx("深度爆改"),
  rewrite: tx("换角度改写"),
};
</script>

<template>
  <div class="space-y-10 pb-10">
    <section class="satin-flow -mx-5 -mt-5 grid text-white md:-mx-8 md:-mt-8 lg:min-h-[min(760px,calc(100vh-150px))] lg:grid-cols-[minmax(0,5fr)_minmax(0,6fr)]" @pointermove="followLight">
      <form class="rise flex flex-col justify-center px-5 py-12 md:px-12 lg:py-16 lg:pl-[max(3rem,calc((100vw-80rem)/2))]" @submit.prevent="start()">
        <h1 class="font-serif text-[44px] leading-[1.2] tracking-[0.04em] md:text-[68px]">{{ tx("今天，") }}<br />{{ tx("拍点什么？") }}</h1>
        <label for="idea" class="mt-6 text-sm leading-6 text-slate-300">{{ tx("写下一个想法，剧本、分镜、画面和配音都会为你备好。") }}</label>
        <textarea
          id="idea" ref="ideaInput" v-model="idea" rows="2" maxlength="2000" :placeholder="tx('一家开在海边的旧书店…')" data-testid="home-idea"
          class="mt-5 w-full resize-none border-0 border-b border-gold-300/70 bg-transparent px-0 py-3 font-serif text-[22px] leading-9 text-white placeholder:text-slate-400 focus:border-gold-200 focus:outline-none"
          @keydown.enter.exact="onEnter"
        />
        <div class="mt-7 flex flex-wrap items-center gap-x-7 gap-y-4 text-sm">
          <button type="submit" class="sheen bg-gold-300 px-9 py-3.5 text-[15px] font-medium text-neutral-950 transition-colors hover:bg-gold-200">{{ tx("开始创作") }}</button>
          <RouterLink to="/ecom/new" class="border-b border-white/30 pb-0.5 text-slate-200 hover:border-white hover:text-white">{{ tx("用商品图做带货视频") }}</RouterLink>
        </div>
      </form>
      <ShowcaseReel class="h-[440px] lg:h-auto" @use="useIdea" />
    </section>

    <div class="mx-auto flex max-w-7xl flex-wrap items-end justify-between gap-4">
      <h2 class="font-serif text-[32px] leading-tight text-neutral-900">{{ tx("我的作品") }}</h2>
      <button
        type="button" :disabled="store.loading"
        class="border-b border-neutral-300 pb-0.5 text-sm text-neutral-600 transition-colors hover:border-neutral-900 hover:text-neutral-900"
        @click="store.loadProjects()"
      >{{ store.loading ? tx("刷新中...") : tx("刷新列表") }}</button>
    </div>

    <div v-if="store.error" class="mx-auto max-w-7xl border-l-2 border-rose-600 bg-rose-50 px-4 py-3 text-sm text-rose-700">{{ txServer(store.error) }}</div>

    <div v-if="store.loading && store.projects.length === 0" class="mx-auto grid max-w-7xl grid-cols-2 gap-x-6 gap-y-10 lg:grid-cols-4">
      <div v-for="i in 4" :key="i" class="aspect-[3/4] animate-pulse bg-neutral-100" />
    </div>

    <p v-else-if="store.projects.length === 0" class="mx-auto max-w-7xl border-t border-neutral-300 pt-6 text-neutral-600">{{ tx("第一支作品会出现在这里。在上面写下想法，或者选一支样片拍同款。") }}</p>

    <div v-else class="mx-auto grid max-w-7xl grid-cols-2 gap-x-6 gap-y-12 lg:grid-cols-4">
      <article
        v-for="proj in store.projects" :key="proj.id"
        class="group flex cursor-pointer flex-col"
        @click="router.push({ name: 'workbench', params: { id: proj.id } })"
      >
        <div class="sheen satin-pearl relative aspect-[3/4] overflow-hidden shadow-md transition-shadow duration-300 group-hover:shadow-xl">
          <img
            v-if="proj.cover_url" :src="buildAuthorizedAssetUrl(proj.cover_url)" :alt="proj.title"
            class="h-full w-full object-cover transition-transform duration-700 motion-safe:group-hover:scale-[1.03]"
          />
          <div v-else class="flex h-full items-center justify-center px-6 text-center">
            <span class="line-clamp-4 font-serif text-[22px] leading-9 text-neutral-700">{{ proj.theme || proj.title }}</span>
          </div>
        </div>
        <div class="mt-4 flex flex-1 flex-col">
          <div class="flex items-center gap-2 text-xs text-neutral-500">
            <ProjectStatusBadge :status="proj.status" :queue="proj.queue" />
            <span class="truncate">{{ MODE_LABELS[proj.mode] || proj.mode }}</span>
          </div>
          <h3 class="mt-2 line-clamp-2 font-serif text-[18px] leading-7 text-neutral-900">{{ proj.title }}</h3>
          <p v-if="proj.error" class="mt-1 line-clamp-1 text-xs text-rose-600">{{ txServer(proj.error) }}</p>
          <div class="mt-auto flex flex-wrap items-center justify-between gap-x-3 gap-y-2 whitespace-nowrap pt-3 text-xs text-neutral-500">
            <span>{{ formatDate(proj.created_at) }}</span>
            <div class="flex items-center gap-4" @click.stop>
              <span v-if="proj.status === 'interrupted'" class="text-amber-700">{{ tx("可续跑") }}</span>
              <button
                v-if="proj.storyboard_id" type="button" class="border-b border-neutral-300 hover:border-neutral-900 hover:text-neutral-900"
                @click="router.push({ name: 'project-canvas', params: { id: proj.id } })"
              >{{ tx("画布") }}</button>
              <button
                type="button" class="border-b border-gold-500 text-neutral-900"
                @click="router.push({ name: 'workbench', params: { id: proj.id } })"
              >{{ tx("打开") }}</button>
            </div>
          </div>
        </div>
      </article>
    </div>

    <CharacterCast class="mx-auto max-w-7xl pt-8" @update:model-value="start($event)">
      <h2 class="mb-6 font-serif text-[32px] leading-tight text-neutral-900">{{ tx("选一位主角开拍") }}</h2>
    </CharacterCast>
  </div>
</template>
