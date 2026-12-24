<script setup lang="ts">
import { tx } from "@/i18n";
// 分组名：点一下就能改，回车或移开保存，Esc 放弃
import { nextTick, ref } from "vue";

const props = defineProps<{ name: string }>();
const emit = defineEmits<{ (e: "rename", name: string): void }>();
const editing = ref(false);
const draft = ref("");
const box = ref<HTMLInputElement>();
async function edit(): Promise<void> {
  draft.value = props.name;
  editing.value = true;
  await nextTick();
  box.value?.select();
}
function finish(save: boolean): void {
  if (!editing.value) return;
  editing.value = false;
  const name = draft.value.trim();
  if (save && name && name !== props.name) emit("rename", name);
}
</script>

<template>
  <input
    v-if="editing" ref="box" v-model="draft" maxlength="30" :aria-label="tx('分组名')" class="nodrag min-w-0 border-b border-gold-500 bg-transparent outline-none"
    @click.stop @blur="finish(true)" @keydown.stop @keydown.enter="!$event.isComposing && finish(true)" @keydown.esc="finish(false)"
  />
  <button v-else type="button" class="nodrag min-w-0 truncate text-left hover:underline hover:decoration-gold-500 hover:underline-offset-4" :title="tx('改名')" @click.stop="edit">{{ name }}</button>
</template>
