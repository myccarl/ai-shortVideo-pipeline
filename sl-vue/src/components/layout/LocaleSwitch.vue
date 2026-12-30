<script setup lang="ts">
import { locale, switchLocale, tx, type Locale } from "@/i18n";

const options: { value: Locale; label: string; lang: string }[] = [
  { value: "zh", label: tx("中文"), lang: "zh-CN" },
  { value: "en", label: locale === "zh" ? "English" : tx("英语"), lang: "en" },
  { value: "ru", label: locale === "zh" ? "Русский" : tx("俄语"), lang: "ru" },
];
</script>

<template>
  <div role="group" :aria-label="tx('切换语言')" class="flex items-center gap-2 whitespace-nowrap text-xs" data-testid="locale-switch">
    <template v-for="(o, i) in options" :key="o.value">
      <span v-if="i" aria-hidden="true" class="text-ink">/</span>
      <button
        type="button"
        :lang="locale === 'zh' ? o.lang : locale"
        :aria-pressed="locale === o.value"
        :data-testid="`locale-${o.value}`"
        :class="locale === o.value ? 'font-semibold underline underline-offset-4' : 'hover:underline'"
        class="py-1"
        @click="locale !== o.value && switchLocale(o.value)"
      >{{ o.label }}</button>
    </template>
  </div>
</template>
