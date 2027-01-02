<script setup lang="ts">
import { computed, ref } from "vue";
import { RouterLink } from "vue-router";
import { buildAuthorizedAssetUrl as asset } from "@/api/webApi";
import type { WebProjectDetail, WebProjectSummary } from "@/types/web";
import { locale, tx } from "@/i18n";
import ProjectStatusBadge from "@/components/workbench/ProjectStatusBadge.vue";
import { local } from "./films";

const props = defineProps<{ projects: WebProjectSummary[] }>();
const active = ref("");
// The demo adapter embeds the complete featured projects in the list.
const featured = computed(() => props.projects.filter((p): p is WebProjectDetail => "final_video" in p));
const others = computed(() => props.projects.filter(p => !("final_video" in p)));
</script>

<template>
  <div class="film text-ink">
    <div class="grid gap-10 md:grid-cols-2 md:gap-6">
      <article v-for="p in featured" :key="p.id" :data-film="p.id">
        <video v-if="active === p.id" class="aspect-video w-full bg-black" :src="asset(p.final_video!.url)"
          :poster="asset(p.cover_url)" :aria-label="p.title" autoplay controls playsinline @ended="active = ''" />
        <button v-else type="button" class="group relative block aspect-video w-full overflow-hidden bg-black text-white"
          :aria-label="local('播放成片', 'Play film', 'Смотреть') + ' · ' + p.title" @click="active = p.id">
          <img class="h-full w-full object-cover transition-transform duration-500 motion-safe:group-hover:scale-105"
            :src="asset(p.cover_url)" alt="" loading="lazy" />
          <span class="absolute inset-x-0 bottom-0 flex items-center gap-3 bg-gradient-to-t from-black/75 px-5 pb-4 pt-14 text-sm font-medium">
            <span class="grid h-10 w-10 place-items-center rounded-full bg-white text-black group-hover:bg-gold-300">
              <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true"><path fill="currentColor" d="M5 2v14l11-7z" /></svg>
            </span>
            {{ local('播放成片', 'Play film', 'Смотреть') }}
            <span class="ml-auto tabular-nums">{{ p.id === 'undo' && locale !== 'zh' ? local('', 'In Chinese', 'На китайском') + ' · ' : '' }}00:30</span>
          </span>
        </button>
        <div :class="['mt-4 flex flex-wrap gap-3', locale === 'ru' ? 'flex-col items-start 2xl:flex-row 2xl:items-center 2xl:justify-between' : 'flex-col items-start sm:flex-row sm:items-center sm:justify-between']">
          <h3 class="font-serif text-3xl font-medium tracking-tight">
            <RouterLink :to="'/projects/' + p.id">{{ p.title }}</RouterLink>
          </h3>
          <div class="flex items-center gap-4 text-sm font-medium">
            <RouterLink class="underline underline-offset-4" :to="'/projects/' + p.id + '/canvas'">{{ tx("画布") }}</RouterLink>
            <RouterLink class="bg-ink px-4 py-2 text-white hover:bg-black" :to="'/projects/' + p.id">
              {{ local('制作流程', 'Making of', 'Как снимали') }} ↗
            </RouterLink>
          </div>
        </div>
        <p class="mt-2 text-sm leading-relaxed text-neutral-500 md:text-base">{{ p.theme }}</p>
      </article>
    </div>
    <details class="mt-9 border-y border-neutral-200 py-4">
      <summary class="cursor-pointer text-sm font-medium">{{ local('更多示例项目', 'More sample projects', 'Другие примеры') }}</summary>
      <div v-for="p in others" :key="p.id" class="mt-4 flex items-center gap-3 text-sm">
        <ProjectStatusBadge :status="p.status" class="shrink-0" />
        <RouterLink class="mr-auto hover:underline" :to="'/projects/' + p.id">{{ p.title }}</RouterLink>
        <RouterLink v-if="p.storyboard_id" class="shrink-0 underline" :to="'/projects/' + p.id + '/canvas'">{{ tx('画布') }}</RouterLink>
      </div>
    </details>
  </div>
</template>
