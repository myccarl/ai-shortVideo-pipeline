<script setup lang="ts">
import LoopClip from "./LoopClip.vue";
import { effectMedia } from "@/components/effects/media";
import cup from "@/assets/wall/cup.mp4";
import cupPoster from "@/assets/wall/cup.webp";
import terrace from "@/assets/wall/terrace.mp4";
import terracePoster from "@/assets/wall/terrace.webp";
import kettle from "@/assets/wall/kettle.mp4";
import kettlePoster from "@/assets/wall/kettle.webp";

/** 一排网点剧照，每格一种颜色，悬停时变成彩色成片。窄屏只留前几条。 */
const strips = [
  effectMedia("embers"),
  effectMedia("neon"),
  { src: kettle, poster: kettlePoster },
  effectMedia("first_snow"),
  { src: cup, poster: cupPoster },
  effectMedia("golden_hour"),
  { src: terrace, poster: terracePoster },
];
const prints = import.meta.glob<string>("@/assets/halftone/*.webp", { eager: true, import: "default" });
const print = (name: string) => Object.entries(prints).find(([path]) => path.endsWith(`/${name}.webp`))?.[1];
const names = ["embers", "neon", "kettle", "first_snow", "cup", "golden_hour", "terrace"];
</script>

<template>
  <div class="flex" aria-hidden="true" data-testid="film-curtain">
    <div v-for="(s, i) in strips" :key="s.src" class="strip" :style="{ backgroundImage: `url(${print(names[i])})`, backgroundColor: `var(--s${i})` }">
      <LoopClip :src="s.src" :poster="s.poster" />
    </div>
  </div>
</template>

<style scoped>
.strip { position: relative; flex: 1 1 0; min-width: 0; overflow: hidden; border-top: 1px solid theme("colors.ink"); background-position: center 22%; background-size: cover; }
.strip + .strip { border-left: 1px solid theme("colors.ink"); }
.strip > :deep(video) { position: absolute; inset: 0; object-position: center 22%; opacity: 0; }
@media (hover: hover) { .strip:hover > :deep(video) { opacity: 1; } }
@media (max-width: 1023px) { .strip:nth-child(n + 6) { display: none; } }
@media (max-width: 639px) { .strip:nth-child(n + 4) { display: none; } }
</style>
