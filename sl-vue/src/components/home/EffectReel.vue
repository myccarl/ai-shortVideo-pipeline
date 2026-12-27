<script setup lang="ts">
import { txServer } from "@/i18n";
import { computed, onMounted, ref } from "vue";
import { RouterLink } from "vue-router";
import { fetchEffectCatalog, type EffectTemplate } from "@/api/effectsApi";
import { effectMedia } from "@/components/effects/media";
import LoopClip from "./LoopClip.vue";

/** 两排反向滑动的效果，点一个直接带去套用。读不到模板就不显示。 */
const templates = ref<EffectTemplate[]>([]);
const rows = computed(() => [0, 1].map((k) => templates.value.filter((_, i) => i % 2 === k)));
onMounted(async () => {
  try {
    templates.value = (await fetchEffectCatalog()).templates;
  } catch {
    templates.value = [];
  }
});
</script>

<template>
  <section v-if="templates.length" data-testid="effect-reel">
    <slot />
    <div class="space-y-1.5 overflow-hidden">
      <div v-for="(row, r) in rows" :key="r" :class="['belt', r ? 'back' : '']">
        <!-- 第二份只为了首尾相接，读屏和键盘都跳过 -->
        <div v-for="copy in 2" :key="copy" class="flex shrink-0 gap-1.5 pr-1.5" :aria-hidden="copy === 2">
          <RouterLink v-for="t in row" :key="t.id" :to="{ name: 'effects', query: { use: t.id } }" class="cell" :tabindex="copy === 2 ? -1 : undefined">
            <LoopClip v-bind="effectMedia(t.id)" />
            <span class="label">{{ txServer(t.title) }}</span>
          </RouterLink>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.belt { display: flex; width: max-content; animation: slide 90s linear infinite; }
.back { animation-direction: reverse; }
.belt:hover, .belt:focus-within { animation-play-state: paused; }
.cell { position: relative; display: block; width: clamp(150px, 17vw, 250px); aspect-ratio: 3 / 4; overflow: hidden; background: theme("colors.neutral.900"); }
.label { position: absolute; inset: auto 0 0; padding: 44px 14px 12px; background: linear-gradient(to top, rgba(5, 8, 15, 0.85), transparent); font-family: theme("fontFamily.serif"); font-size: 20px; font-weight: 900; color: #fff; }
.cell::after { content: ""; position: absolute; inset: 0; border: 2px solid theme("colors.gold.300"); opacity: 0; transition: opacity 0.2s; }
.cell:is(:hover, :focus-visible)::after { opacity: 1; }
@keyframes slide { to { transform: translateX(-50%); } }
@media (prefers-reduced-motion: reduce) { .belt { animation: none; } }
</style>
