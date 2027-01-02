<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { tx } from "@/i18n";
import { pauseOnLeave, playOnHover } from "@/components/studio/studioTypes";
import FilmPlayer from "./FilmPlayer.vue";
import { type Draft, footage, mediaKeys, secondsLabel } from "./story";

const props = defineProps<{ draft: Draft; original: Draft; start: number }>();
const emit = defineEmits<{ shot: [index: number]; exporting: [busy: boolean] }>();
const player = ref<InstanceType<typeof FilmPlayer>>();
const track = ref<HTMLElement>();
const preview = ref<HTMLElement>();
const index = ref(0);
const active = computed(() => props.draft.shots[index.value]);
const scenes = computed(() => props.draft.shots.map(shot => ({
  ...footage(shot.media), duration: shot.seconds, text: shot.text, zoom: shot.zoom, hideText: shot.hideText,
})));
const changed = computed(() => props.draft.shots.map((shot, i) =>
  JSON.stringify(shot) !== JSON.stringify(props.original.shots[i])));
const expanded = ref(false);
const busy = ref(false);
const error = ref("");

watch(index, i => {
  emit("shot", i);
  // Scroll the rail only. Playback shouldn't move the page on mobile.
  const rail = track.value;
  const item = rail?.children[i] as HTMLElement | undefined;
  if (!rail || !item) return;
  if (item.offsetTop < rail.scrollTop || item.offsetTop + item.offsetHeight > rail.scrollTop + rail.clientHeight)
    rail.scrollTop = item.offsetTop - (rail.clientHeight - item.offsetHeight) / 2;
  if (item.offsetLeft < rail.scrollLeft || item.offsetLeft + item.offsetWidth > rail.scrollLeft + rail.clientWidth)
    rail.scrollLeft = item.offsetLeft - (rail.clientWidth - item.offsetWidth) / 2;
}, { flush: "post" });

function seek(i: number) {
  player.value?.pause();
  player.value?.seekShot(i);
}
onMounted(() => seek(props.start));

function retime(event: Event) {
  const input = event.target as HTMLInputElement;
  if (!input.reportValidity()) {
    input.value = String(active.value.seconds);
    return;
  }
  seek(index.value);
  active.value.seconds = input.valueAsNumber;
}

function reset() {
  seek(index.value);
  props.draft.shots[index.value] = { ...props.original.shots[index.value] };
}

function onExport(progress: number) {
  if (busy.value === (progress >= 0)) return;
  busy.value = progress >= 0;
  emit("exporting", busy.value);
  if (busy.value) preview.value?.scrollIntoView({ block: "nearest" });
}
</script>

<template>
  <section class="cutroom bg-white text-sm text-ink">
    <div ref="preview" class="player" :style="{ '--frame': draft.ratio.replace(':', ' / ') }">
      <FilmPlayer ref="player" :shots="scenes" :ratio="draft.ratio" :title="draft.title"
        @shot="index = $event" @exporting="onExport" @error="error = $event" />
    </div>
    <aside class="playlist flex min-h-0 min-w-0 flex-col lg:border-r">
      <div class="row px-4">
        <h3>{{ tx("镜头列表") }}</h3>
        <span class="text-xs">{{ index + 1 }} / {{ scenes.length }}</span>
      </div>
      <div ref="track" class="track">
        <button v-for="(scene, i) in scenes" :key="i" type="button" :class="{ selected: i === index }"
          :disabled="busy" :aria-pressed="i === index" :aria-label="tx('镜头 {0}', [i + 1])" :title="scene.text" @click="seek(i)">
          <video :poster="scene.image" :src="scene.clip" class="h-full w-full object-cover" muted loop playsinline preload="none"
            @mouseenter="playOnHover" @mouseleave="pauseOnLeave" />
          <span>#{{ i + 1 }} · {{ secondsLabel(scene.duration) }}</span>
          <em v-if="draft.cover === i || changed[i]">{{ draft.cover === i ? tx("封面") : tx("有改动") }}</em>
        </button>
      </div>
    </aside>
    <fieldset :disabled="busy" class="adjust min-h-0 min-w-0 px-4 pb-5 lg:overflow-y-auto lg:border-l"
      @focusin="player?.pause()" @pointerdown="player?.pause()">
      <div class="row -mx-4 border-b px-4">
        <h3>{{ tx("镜头 {0}", [index + 1]) }} · {{ secondsLabel(active.seconds) }}</h3>
        <button type="button" class="text-xs disabled:text-neutral-400" :disabled="!changed[index]" @click="reset">
          {{ tx("重置这段") }}
        </button>
      </div>
      <button type="button" class="quick my-4 flex w-full items-center justify-center gap-2 border bg-neutral-50 p-2.5 hover:border-ink"
        @click="active.zoom = 1.24; active.hideText = true">
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true">
          <path d="m10 3 2.4 6.6L19 12l-6.6 2.4L10 21l-2.4-6.6L1 12l6.6-2.4L10 3Zm9-2v6m-3-3h6" />
        </svg>
        {{ tx("人物近一点，别加字") }}
      </button>
      <div class="mb-4 flex flex-wrap items-center justify-between gap-2">
        <label class="flex items-center gap-2">
          {{ tx("时长（秒）") }}
          <input type="number" step="0.01" min="0.01" max="600" required class="w-20 border px-2 py-1.5" :value="active.seconds" @change="retime" />
        </label>
        <button type="button" class="border px-2 py-1.5 text-xs hover:border-ink disabled:bg-neutral-100"
          :disabled="index === draft.cover" @click="draft.cover = index">{{ index === draft.cover ? tx("封面") : tx("设为封面") }}</button>
      </div>
      <div class="flex items-center justify-between">
        <label for="zoom">{{ tx("画面拉近") }}</label>
        <span>{{ Math.round(active.zoom * 100) }}%</span>
      </div>
      <input id="zoom" v-model.number="active.zoom" type="range" min="1" max="1.5" step="0.01" class="my-2 w-full accent-ink" />
      <label class="flex items-center gap-2">
        <input v-model="active.hideText" type="checkbox" class="accent-ink" />
        {{ tx("隐藏这一段的字幕") }}
      </label>
      <label class="my-3 block">
        <span class="text-xs text-neutral-600">{{ draft.locked ? tx("原文已锁定") : tx("字幕") }}</span>
        <textarea v-model="active.text" maxlength="2000" class="mt-1 block w-full resize-y border p-2 read-only:bg-neutral-50" :readonly="draft.locked" rows="3" />
      </label>
      <div class="flex items-center justify-between">
        <h3>{{ tx("替换素材") }}</h3>
        <button type="button" class="text-xs" :aria-expanded="expanded" @click="expanded = !expanded">
          {{ expanded ? tx("收起") : tx("全部素材") }}
        </button>
      </div>
      <div class="assets mt-2 grid grid-cols-5 gap-1.5">
        <button v-for="(key, i) in mediaKeys.slice(0, expanded ? mediaKeys.length : 5)" :key="key" type="button"
          class="aspect-square border-2 border-transparent hover:border-neutral-400 aria-pressed:border-gold-300 lg:aspect-[.89]"
          :aria-pressed="key === active.media" :title="tx('第 {0} 段素材', [i + 1])" @click="active.media = key">
          <img :src="footage(key).image" class="h-full w-full object-cover" :alt="tx('第 {0} 段素材', [i + 1])" />
        </button>
      </div>
    </fieldset>
    <footer class="col-span-full flex flex-wrap items-center justify-between gap-3 border-t px-4 py-2.5 text-[13px]">
      <span role="status" :class="error ? 'text-rose-700' : 'text-neutral-600'">
        {{ error || (busy ? tx("本地实时导出，请保持页面在前台") : tx("静音预演 · 使用本地素材与当前字幕")) }}
      </span>
      <button type="button" :disabled="busy" class="bg-ink px-4 py-2 text-white disabled:opacity-50" @click="error = ''; player?.download()">
        {{ tx("下载样片") }}
      </button>
    </footer>
  </section>
</template>

<style scoped>
.cutroom { display:grid; grid-template-columns:200px minmax(0,1fr) 380px; grid-template-rows:minmax(0,1fr) auto; height:calc(100dvh - 140px); }
.player { container-type:size; display:grid; place-items:center; min-width:0; min-height:0; padding:20px; background:radial-gradient(#1e1e1e38 1px,transparent 1.2px) 0 0 / 22px 22px #ececec; }
.player .film-player:not(:fullscreen, .expanded) { width:min(100%,calc((100cqh - 46px) * var(--frame))); height:min(100%,calc(100cqw / (var(--frame)) + 46px)); }
.playlist { grid-row:1; grid-column:1; }
.row { display:flex; align-items:center; justify-content:space-between; gap:10px; min-height:56px; }
h3 { font-size:15px; font-weight:500; }
.track { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); grid-auto-rows:max-content; align-content:start; gap:8px; overflow:auto; padding:5px 12px 12px; position:relative; }
.track button { position:relative; overflow:hidden; aspect-ratio:9/16; width:100%; background:#1e1e1e; }
.track button.selected { outline:3px solid var(--s0); outline-offset:2px; }
.track span, .track em { position:absolute; left:6px; max-width:calc(100% - 12px); line-height:15px; padding:2px 5px; font-size:10px; overflow-wrap:anywhere; pointer-events:none; }
.track span { top:6px; background:#0009; color:#fff; }
.track em { bottom:6px; background:#fff; font-style:normal; }
@media (max-width:1199px) {
  .cutroom { grid-template-columns:175px minmax(0,1fr) 330px; }
  .player { padding:12px; }
}
@media (max-width:1023px) {
  .cutroom { display:block; height:auto; }
  .player { height:min(55dvh,520px,calc((100vw - 24px) / (var(--frame)) + 70px)); }
  .row { min-height:44px; }
  .track { display:flex; padding:5px 16px 12px; }
  .track button { flex:none; width:78px; height:100px; }
}
</style>
