<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from "vue";

/** 无声循环的小片段：进入视野才加载和播放，离开就停；系统要求减少动态时只显示剧照。 */
defineProps<{ src: string; poster: string }>();
const video = ref<HTMLVideoElement>();
const still = typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;
let watcher: IntersectionObserver | undefined;
let visible = false;

function sync(): void {
  if (visible && !document.hidden) void video.value?.play()?.catch(() => undefined);
  else video.value?.pause();
}
onMounted(() => {
  if (still || typeof IntersectionObserver === "undefined" || !video.value) return;
  watcher = new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    sync();
  });
  watcher.observe(video.value);
  document.addEventListener("visibilitychange", sync);
});
onBeforeUnmount(() => {
  watcher?.disconnect();
  document.removeEventListener("visibilitychange", sync);
});
</script>

<template>
  <video ref="video" :src="src" :poster="poster" muted loop playsinline preload="none" tabindex="-1" aria-hidden="true" class="h-full w-full object-cover" />
</template>
