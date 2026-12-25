<script setup lang="ts">
import { tx } from "@/i18n";
import { onBeforeUnmount, ref, watch } from "vue";

/** 一张图的位置：点击、拖入或粘贴；按成片画幅裁着显示，看到的就是会用的部分。 */
const props = defineProps<{ modelValue: File | null; label: string; ratio: string; active?: boolean }>();
const emit = defineEmits<{ (e: "update:modelValue", file: File | null): void; (e: "problem", text: string): void; (e: "focus"): void }>();
const over = ref(false);
const url = ref("");

watch(() => props.modelValue, (file) => {
  if (url.value) URL.revokeObjectURL(url.value);
  url.value = file ? URL.createObjectURL(file) : "";
}, { immediate: true });
onBeforeUnmount(() => { if (url.value) URL.revokeObjectURL(url.value); });

function take(file?: File | null): void {
  over.value = false;
  if (!file) return;
  if (!/^image\/(jpeg|png|webp)$/.test(file.type)) return emit("problem", tx("只支持 JPG、PNG 或 WebP 图片"));
  if (file.size > 10 * 1024 * 1024) return emit("problem", tx("图片不能超过 10MB"));
  emit("update:modelValue", file);
}
function pick(event: Event): void {
  const input = event.target as HTMLInputElement;
  take(input.files?.[0]);
  input.value = "";
}
</script>

<template>
  <label
    :class="['slot group', over || active ? 'border-gold-300' : 'border-white/25 hover:border-white/60', modelValue ? '' : 'border-dashed']"
    :style="{ aspectRatio: ratio }" @click="emit('focus')"
    @dragover.prevent="over = true" @dragleave="over = false" @drop.prevent="take($event.dataTransfer?.files[0])"
  >
    <input type="file" accept="image/jpeg,image/png,image/webp" class="sr-only" :aria-label="label" @change="pick" />
    <img v-if="url" :src="url" alt="" class="absolute inset-0 h-full w-full object-cover" />
    <span v-else class="m-auto px-3 text-center text-sm leading-6 text-slate-300"><span class="block text-3xl font-light leading-none text-gold-300">+</span>{{ label }}</span>
    <span v-if="url" class="absolute inset-x-0 bottom-0 bg-ink/75 px-2 py-1.5 text-center text-xs text-white">{{ label }} · {{ tx("点击更换") }}</span>
  </label>
</template>

<style scoped>
.slot { position: relative; display: flex; width: 100%; cursor: pointer; overflow: hidden; border-width: 1px; background: rgba(255, 255, 255, 0.04); transition: border-color 0.2s; }
.slot:focus-within { outline: 2px solid theme("colors.gold.300"); outline-offset: 2px; }
</style>
