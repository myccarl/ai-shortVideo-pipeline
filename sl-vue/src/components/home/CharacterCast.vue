<script setup lang="ts">
import { tx, txServer } from "@/i18n";
import { onMounted, ref } from "vue";
import { buildAuthorizedAssetUrl, fetchCharacterLibrary } from "@/api/webApi";

/** 一排可选的主角肖像，悬停时换到另一个角度。读不到角色库就不显示，不影响所在页面。 */
defineProps<{ modelValue?: string; compact?: boolean }>();
const emit = defineEmits<{ (e: "update:modelValue", key: string): void }>();
// 另一个角度等第一次悬停再加载
const seen = ref<Record<string, boolean>>({});
const cast = ref<{ key: string; name: string; images: string[] }[]>([]);

onMounted(async () => {
  try {
    const { characters } = await fetchCharacterLibrary();
    cast.value = characters
      .filter((c) => c.usable)
      .map((c) => ({
        key: c.key,
        name: c.builtin ? txServer(c.display_name) : c.display_name,
        images: c.assets.filter((a) => a.enabled && a.url).slice(0, 2).map((a) => buildAuthorizedAssetUrl(`${a.url}?thumb=1`)),
      }))
      .filter((c) => c.images.length);
  } catch {
    cast.value = [];
  }
});
</script>

<template>
  <section v-if="cast.length" data-testid="character-cast">
    <slot />
    <div :class="compact ? 'grid grid-cols-4 gap-2 sm:grid-cols-6' : 'cast-row flex snap-x gap-4 overflow-x-auto pb-4 lg:gap-5'">
      <button
        v-for="c in cast" :key="c.key" type="button" :aria-pressed="modelValue === c.key"
        :class="['cast group text-left', compact ? '' : 'w-[46%] shrink-0 snap-start sm:w-[30%] lg:w-[calc((100%-60px)/4)]']"
        @pointerenter="seen[c.key] = true" @focus="seen[c.key] = true"
        @click="emit('update:modelValue', modelValue === c.key ? '' : c.key)"
      >
        <span :class="['relative block aspect-[3/4] overflow-hidden bg-neutral-200', modelValue === c.key ? 'outline outline-2 outline-offset-[-2px] outline-gold-500' : '']">
          <img v-for="(src, i) in seen[c.key] ? c.images : c.images.slice(0, 1)" :key="src" :src="src" :alt="i ? '' : c.name" loading="lazy" class="absolute inset-0 h-full w-full object-cover object-top" />
          <span v-if="!compact" class="film absolute inset-x-0 bottom-0 bg-gradient-to-t from-neutral-950/80 to-transparent px-4 pb-4 pt-16 text-white">
            <span class="block font-serif text-2xl">{{ c.name }}</span>
            <span class="pick mt-1 block text-sm text-gold-200">{{ tx("让 TA 出镜 →") }}</span>
          </span>
        </span>
        <span v-if="compact" class="mt-1.5 block truncate text-xs text-neutral-700">{{ c.name }}</span>
      </button>
    </div>
  </section>
</template>

<style scoped>
.cast img { transition: opacity 0.7s, transform 1.4s cubic-bezier(0.22, 1, 0.36, 1); }
.cast img + img { opacity: 0; }
.cast-row { scrollbar-width: thin; scrollbar-color: theme("colors.neutral.300") transparent; }
.pick { opacity: 0.75; transition: opacity 0.3s; }
@media (hover: hover) {
  .cast:hover img { transform: scale(1.04); }
  .cast:hover img + img { opacity: 1; }
  .cast:hover .pick { opacity: 1; }
}
@media (prefers-reduced-motion: reduce) {
  .cast img { transition: none; }
  .cast:hover img { transform: none; }
}
</style>
