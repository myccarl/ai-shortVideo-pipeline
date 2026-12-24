<script setup lang="ts">
import { tx } from "@/i18n";
import { nextTick, onBeforeUnmount, onMounted, ref } from "vue";
import coffee from "@/assets/showcase/coffee.mp4";
import coffeePoster from "@/assets/showcase/coffee.jpg";
import linwan from "@/assets/showcase/dali-linwan.mp4";
import linwanPoster from "@/assets/showcase/dali-linwan.jpg";
import linzhiqiu from "@/assets/showcase/dali-linzhiqiu.mp4";
import linzhiqiuPoster from "@/assets/showcase/dali-linzhiqiu.jpg";

/** 首页样片：都是本项目跑出来的成片。只有展开的那支在播放，播完换下一支。 */
const emit = defineEmits<{ (e: "use", theme: string): void }>();
const clips = [
  { src: linwan, poster: linwanPoster, tag: tx("情感故事"), title: tx("辞职去大理开咖啡馆"), theme: tx("35 岁辞职去大理开咖啡馆") },
  { src: coffee, poster: coffeePoster, tag: tx("知识科普"), title: tx("一杯手冲是怎么做出来的"), theme: tx("一杯手冲咖啡是怎么做出来的") },
  { src: linzhiqiu, poster: linzhiqiuPoster, tag: tx("情感故事"), title: tx("深夜，她终于做了决定"), theme: tx("35 岁那年，我决定辞职去过另一种生活") },
];
const active = ref(0);
const progress = ref(0);
const videos = ref<HTMLVideoElement[]>([]);
const still = typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;

async function show(index: number): Promise<void> {
  if (index !== active.value) videos.value[active.value]?.load(); // 停下并回到无字剧照
  active.value = index;
  progress.value = 0;
  await nextTick();
  const video = videos.value[index];
  if (!video || still || document.hidden) return;
  video.currentTime = 0;
  void video.play()?.catch(() => undefined);
}
function onTime(event: Event, index: number): void {
  const video = event.target as HTMLVideoElement;
  if (index === active.value && video.duration) progress.value = video.currentTime / video.duration;
}
function onVisibility(): void {
  const video = videos.value[active.value];
  if (document.hidden) video?.pause();
  else if (!still) void video?.play()?.catch(() => undefined);
}
onMounted(() => {
  void show(0);
  document.addEventListener("visibilitychange", onVisibility);
});
onBeforeUnmount(() => document.removeEventListener("visibilitychange", onVisibility));
</script>

<template>
  <div class="flex gap-1.5" data-testid="showcase">
    <div
      v-for="(clip, i) in clips" :key="clip.src"
      :class="['reel relative min-w-0 overflow-hidden bg-neutral-950', i === active ? 'is-active' : 'cursor-pointer']"
      @mouseenter="i !== active && show(i)"
      @click="i !== active && show(i)"
    >
      <video
        ref="videos" :src="clip.src" :poster="clip.poster" muted playsinline preload="none"
        class="absolute inset-0 h-full w-full object-cover" @timeupdate="onTime($event, i)" @ended="show((i + 1) % clips.length)"
      />
      <div class="shade absolute inset-0" />
      <div class="caption absolute inset-x-0 bottom-0 flex items-end gap-4 p-5 text-white" :inert="i !== active">
        <div class="min-w-0">
          <p class="text-xs text-gold-200">{{ tx("样片 · {0}", [clip.tag]) }}</p>
          <p class="mt-1 truncate font-serif text-xl">{{ clip.title }}</p>
        </div>
        <button type="button" class="ml-auto shrink-0 bg-white px-4 py-2 text-sm text-neutral-900 transition-colors hover:bg-gold-200" @click.stop="emit('use', clip.theme)">{{ tx("拍同款") }}</button>
      </div>
      <div v-if="i === active" class="absolute inset-x-0 bottom-0 h-0.5 bg-white/20"><div class="h-full origin-left bg-gold-300" :style="{ transform: `scaleX(${progress})` }" /></div>
    </div>
  </div>
</template>

<style scoped>
.reel { flex: 1 1 0; transition: flex-grow 0.9s cubic-bezier(0.22, 1, 0.36, 1); }
.reel.is-active { flex-grow: 4.2; }
.shade { background: rgba(7, 14, 32, 0.5); transition: background 0.6s; }
.is-active .shade { background: linear-gradient(to top, rgba(7, 14, 32, 0.82), transparent 32%); }
.caption { opacity: 0; transition: opacity 0.3s; }
.is-active .caption { opacity: 1; transition: opacity 0.6s 0.45s; }
@media (prefers-reduced-motion: reduce) {
  .reel, .shade, .caption, .is-active .caption { transition: none; }
}
</style>
