<script setup lang="ts">
import { computed } from "vue";
import type { CaptionStyle } from "@/api/commercial";
import { tx } from "@/i18n";

const props = defineProps<{ current?: CaptionStyle; original?: CaptionStyle; disabled: boolean; pending: boolean }>();
const emit = defineEmits<{ edit: [style?: CaptionStyle]; preview: [] }>();
const style = computed<CaptionStyle>(() => props.current ?? { preset: "white", size: 100, x: 50, y: 75 });
const presets = { white: tx("白字描边"), warm: tx("暖黄描边"), box: tx("白字黑底") };
const sliders = [
  ["size", tx("字号"), 50, 200], ["x", tx("水平位置"), 0, 100], ["y", tx("垂直位置"), 0, 100],
] as const;
</script>

<template>
  <fieldset class="grid gap-2 border-y border-neutral-200 py-3 text-xs" :disabled="disabled">
    <div class="flex flex-wrap gap-2 items-center justify-between">
      <b>{{ tx("本镜字幕样式") }}</b>
      <button type="button" class="underline" data-testid="caption-undo" @click="emit('edit', original)">{{ tx("撤销样式修改") }}</button>
    </div>
    <div class="flex flex-wrap gap-1">
      <button type="button" class="option" data-testid="caption-original" :aria-pressed="!current" @click="emit('edit')">{{ tx("原样") }}</button>
      <button v-for="(label, key) in presets" :key="key" type="button" class="option" :data-testid="'caption-'+key"
        :aria-pressed="current?.preset === key" @click="emit('edit', { ...style, preset: key })">
        <span :class="key" aria-hidden="true">{{ tx('字') }}</span> {{ label }}
      </button>
    </div>
    <label v-for="[key,label,min,max] in sliders" :key="key" class="grid grid-cols-[min(10em,34%)_1fr_3.5em] items-center gap-2">
      {{ label }}
      <input type="range" class="min-w-0 w-full" :data-testid="'caption-'+key" :min="min" :max="max" :value="style[key]"
        @input="emit('edit', { ...style, [key]: Number(($event.target as HTMLInputElement).value) })" />
      <output class="font-mono text-right">{{ style[key] }}%</output>
    </label>
    <p class="text-neutral-500">{{ tx("位置从画面左上角算起。只改本镜内的字幕，跨镜部分保持原样。") }}</p>
    <button v-if="!disabled || pending" type="button" class="justify-self-start border border-gold-700 text-gold-700 px-3 py-2"
      data-testid="caption-preview" @click="emit('preview')">{{ pending ? tx("正在本机合成…") : tx("预览本镜字幕") }}</button>
  </fieldset>
</template>

<style scoped>
.option { @apply border border-neutral-200 px-2 py-1.5; }
.option[aria-pressed=true] { @apply border-gold-700 font-bold; }
.option span { display: inline-block; padding: 1px 4px; color: white; background: #655b50; text-shadow: 0 0 2px black; }
.option .warm { color: #ffda68; }
.option .box { background: #171717; border-radius: 3px; }
</style>
