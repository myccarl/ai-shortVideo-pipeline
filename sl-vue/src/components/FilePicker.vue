<script setup lang="ts">
import { ref } from "vue";
import { tx } from "@/i18n";

// The browser's native file button follows the OS language, not the studio language.
defineOptions({ inheritAttrs: false });
const emit = defineEmits<{ change: [event: Event] }>();
const name = ref("");
function select(event: Event) {
  emit("change", event);
  name.value = (event.target as HTMLInputElement).files?.[0]?.name ?? "";
}
</script>

<template>
  <span class="relative inline-flex max-w-full items-center gap-2 rounded border border-neutral-300 px-3 py-2 focus-within:ring-2 has-[:disabled]:opacity-50">
    <input v-bind="$attrs" type="file" :title="tx('选择文件')" :aria-label="tx('选择文件')"
      class="absolute inset-0 h-full w-full cursor-pointer opacity-0 disabled:cursor-not-allowed" @change="select" />
    <span class="shrink-0">{{ tx("选择文件") }}</span>
    <span v-if="name" class="truncate">{{ name }}</span>
  </span>
</template>
