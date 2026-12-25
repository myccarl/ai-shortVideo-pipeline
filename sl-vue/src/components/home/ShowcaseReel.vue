<script setup lang="ts">
import { tx } from "@/i18n";
import { nextTick, onBeforeUnmount, onMounted, ref } from "vue";
import coffee from "@/assets/showcase/coffee.mp4";
import coffeePoster from "@/assets/showcase/coffee.jpg";
import linwan from "@/assets/showcase/dali-linwan.mp4";
import linwanPoster from "@/assets/showcase/dali-linwan.jpg";
import linzhiqiu from "@/assets/showcase/dali-linzhiqiu.mp4";
import linzhiqiuPoster from "@/assets/showcase/dali-linzhiqiu.jpg";

/** 首页样片：都是本项目跑出来的成片。只有亮着的那支在播放，播完换下一支。 */
const emit = defineEmits<{ (e: "use", theme: string): void }>();
const clips = [
  { src: linwan, poster: linwanPoster, title: tx("辞职去大理开咖啡馆"), theme: tx("35 岁辞职去大理开咖啡馆") },
  { src: coffee, poster: coffeePoster, title: tx("一杯手冲是怎么做出来的"), theme: tx("一杯手冲咖啡是怎么做出来的") },
  { src: linzhiqiu, poster: linzhiqiuPoster, title: tx("深夜，她终于做了决定"), theme: tx("35 岁那年，我决定辞职去过另一种生活") },
];
const active = ref(0);
const progress = ref(0);
const videos = ref<HTMLVideoElement[]>([]);
const still = typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;

let inView = true;
let watcher: IntersectionObserver | undefined;

async function show(index: number): Promise<void> {
  if (index !== active.value) videos.value[active.value]?.load(); // 停下并回到无字剧照
  active.value = index;
  progress.value = 0;
  await nextTick();
  const video = videos.value[index];
  if (!video || still || document.hidden || !inView) return;
  video.currentTime = 0;
  void video.play()?.catch(() => undefined);
}
function onTime(event: Event, index: number): void {
  const video = event.target as HTMLVideoElement;
  if (index === active.value && video.duration) progress.value = video.currentTime / video.duration;
}
function onVisibility(): void {
  const video = videos.value[active.value];
  if (document.hidden || !inView) video?.pause();
  else if (!still) void video?.play()?.catch(() => undefined);
}
onMounted(() => {
  if (typeof IntersectionObserver === "undefined") void show(0);
  else {
    inView = false; // 滚到这里才开始加载
    watcher = new IntersectionObserver(([entry]) => {
      inView = entry.isIntersecting;
      onVisibility();
    });
    watcher.observe(videos.value[0]);
  }
  document.addEventListener("visibilitychange", onVisibility);
});
onBeforeUnmount(() => {
  watcher?.disconnect();
  document.removeEventListener("visibilitychange", onVisibility);
});
</script>

<template>
  <div class="grid grid-cols-3 gap-2 md:gap-4" data-testid="showcase">
    <article
      v-for="(clip, i) in clips" :key="clip.src"
      :class="['film min-w-0', i === active ? 'is-active' : 'cursor-pointer']"
      @mouseenter="i !== active && show(i)"
      @click="i !== active && show(i)"
    >
      <div class="relative aspect-[9/16] overflow-hidden bg-neutral-900">
        <video
          ref="videos" :src="clip.src" :poster="clip.poster" muted playsinline preload="none"
          class="absolute inset-0 h-full w-full object-cover" @timeupdate="onTime($event, i)" @ended="show((i + 1) % clips.length)"
        />
        <div v-if="i === active" class="absolute inset-x-0 bottom-0 h-1 bg-white/20"><div class="h-full origin-left bg-gold-300" :style="{ transform: `scaleX(${progress})` }" /></div>
      </div>
      <p class="mt-3 line-clamp-2 text-[13px] font-medium leading-5 text-white md:text-base md:leading-6">{{ clip.title }}</p>
      <button type="button" class="mt-1.5 text-left text-[13px] underline decoration-gold-300/60 underline-offset-4 text-gold-200 transition-colors hover:text-white hover:decoration-gold-200" @click.stop="emit('use', clip.theme)">{{ tx("拍同款") }}</button>
    </article>
  </div>
</template>

<style scoped>
.film video { filter: saturate(0.75) brightness(0.72); transition: filter 0.6s; }
.film.is-active video { filter: none; }
</style>
