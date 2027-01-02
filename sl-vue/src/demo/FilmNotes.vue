<script setup lang="ts">
import { computed } from "vue";
import { buildAuthorizedAssetUrl as asset } from "@/api/webApi";
import type { WebProjectDetail } from "@/types/web";
import type { StudioSelection } from "@/components/studio/studioTypes";
import { films, local } from "./films";

const props = defineProps<{ project: WebProjectDetail; selected: StudioSelection }>();
const emit = defineEmits<{ select: [StudioSelection] }>();
const film = computed(() => films().find(f => f.id === props.project.id)!);
const board = (n: number) => asset(`media/films/${film.value.id}-board${n}.jpg`);
</script>

<template>
  <aside class="min-h-0 overflow-y-auto border-l border-neutral-200 bg-white px-5 py-5 text-sm" data-testid="film-notes">
    <h2 class="text-xl font-semibold">{{ local("制作流程", "Making of", "Как снимали") }}</h2>
    <h3 class="mb-1 mt-4 font-semibold">{{ local("创意与剪辑", "Concept and edit", "Идея и монтаж") }}</h3>
    <p class="leading-relaxed text-neutral-600">{{ film.edit }}</p>
    <h3 class="mb-2 mt-5 font-semibold">{{ local("分镜初稿", "Original boards", "Первая раскадровка") }}</h3>
    <div class="flex gap-2">
      <a v-for="n in film.boards" :key="n" :href="board(n)" target="_blank" rel="noopener"
        class="relative min-w-0 max-w-[48%] flex-1 overflow-hidden border border-neutral-200 hover:border-black">
        <img :src="board(n)" :alt="film.title + ' · ' + n" loading="lazy" class="aspect-video w-full object-cover object-top" />
        <span class="absolute bottom-0 right-0 bg-black px-1 text-xs text-white">{{ n }} ↗</span>
      </a>
    </div>
    <p v-if="film.id === 'cut'" class="mt-2 text-xs leading-5 text-neutral-500">
      {{ local("初稿从餐馆开场。终剪直接切入夜班办公室，赛车留到最后揭晓。","The restaurant opening became a night shift. The car reveal moved to the end.","Вместо ресторана в начале появился ночной офис. Автомобиль оставили на финал.") }}
    </p>
    <h3 class="mb-1 mt-5 font-semibold">{{ local("画面与声音", "Picture and sound", "Изображение и звук") }}</h3>
    <p class="mb-4 leading-relaxed text-neutral-600">
      {{ film.id === 'undo'
        ? local("用分镜首帧生成 9 段视频，穿插新版工作台画面。老板的两句对白单独录制，按口型对齐后加入字幕。",
          "Nine clips began as storyboard frames. We cut in the new studio UI, synced the boss’s two lines and added captions.",
          "По раскадровке создали девять фрагментов, добавили интерфейс студии, синхронизировали реплики босса и наложили субтитры.")
        : local("办公室和赛道都用红灯串场。三种语言共用赛车镜头，分别调整对白、字幕和画布画面。",
          "Red lights link the office to the track. The three cuts share racing footage, with localized voices, captions and studio screens.",
          "Красные огни связывают офис и трассу. Во всех трёх версиях заезд один, а реплики, субтитры и интерфейс меняются.") }}
    </p>
    <h3 class="mb-1 mt-5 font-semibold">{{ local("分段回看", "Scene breakdown", "По сценам") }}</h3>
    <button v-for="s in project.shots" :key="s.index" type="button" :aria-pressed="selected === s.index"
      class="flex w-full gap-3 border-t border-neutral-200 py-3 text-left hover:bg-neutral-50 aria-pressed:bg-neutral-100"
      @click="emit('select', s.index)">
      <span class="w-24 shrink-0">
        <img :src="asset(s.first_frame_url!)" class="aspect-video w-full object-cover" alt="" loading="lazy" />
        <span class="mt-1 block font-mono text-xs text-neutral-500">▶ 00:{{ film.sections[s.index][0].toFixed(1).padStart(4, "0") }}</span>
      </span>
      <span>{{ s.scene_summary }}<strong v-if="s.narration_segment" class="mt-1 block font-medium">{{ s.narration_segment }}</strong></span>
    </button>
    <button type="button" class="mt-2 w-full bg-ink p-3 text-white" @click="emit('select', 'final')">
      {{ local("看完整成片", "Full film", "Ролик целиком") }} · 00:30
    </button>
  </aside>
</template>
