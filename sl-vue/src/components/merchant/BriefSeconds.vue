<script setup lang="ts">
import { computed } from "vue";
import { tx } from "@/i18n";
defineProps<{ label: string; name: string }>();
const ms = defineModel<number>({ required: true });
const seconds = computed({
  get: () => ms.value / 1000,
  set: (raw: number | string) => {
    const n = Number(raw);
    // Preserve invalid input as invalid. Never turn an out-of-range value
    // into a shorter, confirmable duration behind the user's back.
    ms.value = Math.round(n * 1000);
  },
});
</script>

<template>
  <label>{{ label }}
    <input type="number" :name="name" min="0" step="0.001" max="600" inputmode="decimal"
      v-model.number="seconds" />
    <span v-if="ms < 0 || ms > 600000" class="text-rose-700">{{ tx("请输入 0 至 600 秒") }}</span>
  </label>
</template>
