<script setup lang="ts">
import { tx, txServer } from "@/i18n";
// 选中主角后的面板：看清楚项目在用哪张定妆照、库里换成了哪张，以及哪些镜头还是旧样子。
import { computed } from "vue";
import { RouterLink } from "vue-router";
import { projectCharacterUrl } from "@/api/webApi";
import type { StudioShot } from "@/components/studio/studioTypes";
import type { ProjectCharacter } from "@/types/web";

const props = defineProps<{
  projectId: string;
  character: ProjectCharacter;
  shots: StudioShot[];
  /** 成片已经做好：由顶部的更新清单统一报价重拍 */
  completed: boolean;
  submitting: boolean;
}>();
const emit = defineEmits<{ (e: "sync"): void; (e: "focus", index: number): void; (e: "close"): void }>();

const staleShots = computed(() => props.shots.filter((s) => s.raw.character_stale));
</script>

<template>
  <section class="cv-panel w-full max-w-[600px] space-y-3 p-4 text-sm" data-testid="cv-character-panel">
    <div class="flex items-center gap-3">
      <h2 class="truncate font-serif text-xl text-neutral-900">{{ txServer(character.title) }}</h2>
      <span v-if="character.one_off" class="ml-auto shrink-0 text-xs text-neutral-500">{{ tx("只为这条视频设计") }}</span>
      <RouterLink v-else class="ml-auto shrink-0 text-xs text-blue-600 underline underline-offset-2" to="/characters">{{ tx("去角色库修改") }}</RouterLink>
      <button type="button" class="h-7 w-7 shrink-0 rounded-full text-neutral-500 hover:bg-neutral-100" :aria-label="tx('关闭')" @click="emit('close')">✕</button>
    </div>
    <p v-if="character.description" class="line-clamp-2 text-xs leading-5 text-neutral-500">{{ txServer(character.description) }}</p>

    <div v-if="character.stale" class="flex flex-wrap items-center gap-4 rounded-lg bg-amber-100 p-3 text-amber-700">
      <div class="flex items-center gap-2">
        <figure v-if="character.has_image" class="text-center text-[11px]">
          <img :src="projectCharacterUrl(projectId, 'used', character.version)" :alt="tx('项目在用的定妆照')" class="h-20 w-[60px] object-cover object-top opacity-70" />
          <figcaption class="mt-1">{{ tx("在用") }}</figcaption>
        </figure>
        <span v-if="character.has_image" aria-hidden="true">→</span>
        <figure class="text-center text-[11px]">
          <img :src="projectCharacterUrl(projectId, 'latest', character.latest_version)" :alt="tx('角色库里的新定妆照')" class="h-20 w-[60px] object-cover object-top outline outline-1 outline-offset-2 outline-gold-500" />
          <figcaption class="mt-1">{{ tx("新图") }}</figcaption>
        </figure>
      </div>
      <div class="min-w-[200px] flex-1 text-xs leading-5">
        <p v-if="completed">{{ tx("角色库里换了定妆照。要让成片跟着换，请在顶部的更新清单里确认价格后重拍。") }}</p>
        <template v-else>
          <p>{{ tx("角色库里换了定妆照。改用新图不花钱，已拍好的镜头不会自动重拍，手选的首帧要重新挑。") }}</p>
          <button
            type="button" class="mt-2 rounded-md bg-neutral-900 px-3 py-1.5 text-white disabled:opacity-40"
            :disabled="submitting" data-testid="cv-character-sync" @click="emit('sync')"
          >{{ tx("接下来用新图") }}</button>
        </template>
      </div>
    </div>

    <div v-if="shots.length" class="flex flex-wrap items-center gap-2 text-xs">
      <span class="text-neutral-500">{{ staleShots.length ? tx("还是旧样子的镜头") : tx("出现在全部镜头里") }}</span>
      <button
        v-for="s in staleShots.length ? staleShots : shots" :key="s.index" type="button"
        class="rounded-md bg-neutral-100 px-2.5 py-1 text-neutral-700 hover:bg-blush-100" @click="emit('focus', s.index)"
      >{{ tx("镜头 {0}", [s.no]) }}</button>
    </div>
  </section>
</template>
