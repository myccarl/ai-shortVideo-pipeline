<script setup lang="ts">
import LoopClip from "./LoopClip.vue";

/** 一排网点剧照，每格一种颜色和一个题材，悬停时变成彩色成片。窄屏只留前几条。
 *  片子由画布生成；加一条就在 strips/ 放同名 mp4 和 webp，在 halftone/ 放网点图。 */
const names = ["ramen", "market", "lighthouse", "cat", "perfume", "tea", "train"];
const files = import.meta.glob<string>(["@/assets/strips/*", "@/assets/halftone/*.webp"], { eager: true, query: "?url", import: "default" });
const file = (path: string) => Object.entries(files).find(([key]) => key.endsWith(path))?.[1] ?? "";
const strips = names.map((name) => ({ src: file(`/strips/${name}.mp4`), poster: file(`/strips/${name}.webp`), print: file(`/halftone/${name}.webp`) }));
</script>

<template>
  <div class="flex" aria-hidden="true" data-testid="film-curtain">
    <div v-for="(s, i) in strips" :key="names[i]" class="strip" :style="{ backgroundImage: `url(${s.print})`, backgroundColor: `var(--s${i})` }">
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
