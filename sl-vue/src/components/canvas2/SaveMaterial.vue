<script setup lang="ts">
import { tx } from "@/i18n";
// 把一张首帧存成场景或道具：别的镜头、别的项目都能再用。不花钱。
import { ref } from "vue";
import { useWebProjectStore } from "@/stores/webProjectStore";
import type { MaterialKind } from "@/types/web";

const props = defineProps<{ index: number; n: number; submitting: boolean }>();
const store = useWebProjectStore();
const open = ref(false);
const kind = ref<MaterialKind>("place");
const title = ref("");
const done = ref("");
const KINDS: { value: MaterialKind; label: string }[] = [
  { value: "place", label: tx("拍摄场景") },
  { value: "prop", label: tx("道具") },
];

async function save(): Promise<void> {
  if (!title.value.trim() || props.submitting) return;
  const placed = await store.keepFrame(props.index, props.n, kind.value, title.value.trim());
  if (placed == null) return;
  open.value = false;
  done.value = placed
    ? tx("已存成素材并放上画布，点开它可以选用在哪些镜头。")
    : tx("已存进素材库。画布上的场景和道具已满，移走一个才能放上来。");
}
</script>

<template>
  <div class="border-t border-white/15 pt-4 text-[13px]">
    <p v-if="done" role="status" class="leading-6 text-gold-200">{{ done }}</p>
    <button v-else-if="!open" type="button" class="underline underline-offset-4 hover:text-white" data-testid="cv-keep-open" @click="open = true">{{ tx("存成素材，给别的镜头用") }}</button>
    <form v-else class="space-y-3" @submit.prevent="save">
      <div class="flex gap-2">
        <button
          v-for="k in KINDS" :key="k.value" type="button" :aria-pressed="k.value === kind"
          :class="['border px-3 py-1', k.value === kind ? 'border-gold-300 text-gold-200' : 'border-white/20 hover:border-white/50']" @click="kind = k.value"
        >{{ k.label }}</button>
      </div>
      <div class="flex gap-2">
        <input
          v-model="title" maxlength="40" :placeholder="tx('起个名字')" :aria-label="tx('素材名称')" data-testid="cv-keep-title"
          class="min-w-0 flex-1 border border-white/20 bg-white/5 px-3 py-2 text-white placeholder:text-slate-400 focus:border-gold-300 focus:outline-none"
        />
        <button type="submit" class="border border-gold-300 px-4 text-gold-200 hover:bg-gold-300 hover:text-neutral-950 disabled:opacity-40" :disabled="submitting || !title.trim()" data-testid="cv-keep-save">{{ tx("保存") }}</button>
      </div>
    </form>
  </div>
</template>
