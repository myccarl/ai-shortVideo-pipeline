<script setup lang="ts">
import LoopClip from "./LoopClip.vue";
import closeUp from "@/assets/wall/close-up.mp4";
import closeUpPoster from "@/assets/wall/close-up.webp";
import cup from "@/assets/wall/cup.mp4";
import cupPoster from "@/assets/wall/cup.webp";
import kettle from "@/assets/wall/kettle.mp4";
import kettlePoster from "@/assets/wall/kettle.webp";
import nightPhone from "@/assets/wall/night-phone.mp4";
import nightPhonePoster from "@/assets/wall/night-phone.webp";
import pour from "@/assets/wall/pour.mp4";
import pourPoster from "@/assets/wall/pour.webp";
import terrace from "@/assets/wall/terrace.mp4";
import terracePoster from "@/assets/wall/terrace.webp";
import windowSeat from "@/assets/wall/window.mp4";
import windowSeatPoster from "@/assets/wall/window.webp";

/** 首屏背景：一排斜切的竖屏镜头同时在放，悬停的那条展开。窄屏只留前几条。 */
const strips = [
  { src: kettle, poster: kettlePoster },
  { src: closeUp, poster: closeUpPoster },
  { src: pour, poster: pourPoster },
  { src: nightPhone, poster: nightPhonePoster },
  { src: cup, poster: cupPoster },
  { src: terrace, poster: terracePoster },
  { src: windowSeat, poster: windowSeatPoster },
];
</script>

<template>
  <div class="curtain absolute inset-y-0 flex gap-1.5" aria-hidden="true" data-testid="film-curtain">
    <div v-for="(s, i) in strips" :key="s.src" class="strip relative min-w-0 overflow-hidden" :style="{ '--i': i }">
      <div class="picture absolute inset-y-0"><LoopClip :src="s.src" :poster="s.poster" /></div>
    </div>
  </div>
</template>

<style scoped>
.curtain { left: -7%; right: -7%; }
.strip {
  flex: 1 1 0; transform: skewX(-7deg); background: theme("colors.neutral.900");
  transition: flex-grow 0.8s cubic-bezier(0.22, 1, 0.36, 1);
  animation: drop 1.1s cubic-bezier(0.22, 1, 0.36, 1) backwards; animation-delay: calc(var(--i) * 70ms);
}
.strip:nth-child(even) { animation-name: lift; }
/* 画面反向摆正，并留出斜切吃掉的两侧 */
.picture { left: -34%; right: -34%; transform: skewX(7deg); }
@keyframes drop { from { clip-path: inset(0 0 100% 0); } to { clip-path: inset(0); } }
@keyframes lift { from { clip-path: inset(100% 0 0 0); } to { clip-path: inset(0); } }
@media (hover: hover) { .strip:hover { flex-grow: 1.9; } }
@media (max-width: 1023px) { .strip:nth-child(n + 6) { display: none; } }
@media (max-width: 639px) {
  .curtain { left: -16%; right: -16%; }
  .strip:nth-child(n + 4) { display: none; }
}
</style>
