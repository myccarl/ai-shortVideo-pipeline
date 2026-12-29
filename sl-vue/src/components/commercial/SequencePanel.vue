<script setup lang="ts">
import { computed, ref } from "vue";
import type { Cut, Slot } from "@/api/commercial";
import { tx } from "@/i18n";

const props = defineProps<{ sequence: Slot[]; masters: Cut[]; index: number; fps: number; undoable: boolean }>();
const emit = defineEmits<{ change: [slots: Slot[], index: number]; undo: []; preview: []; insert: [source: string]; move: [from: number, to: number] }>();
const slot = computed(() => props.sequence[props.index]);
const origin = ref("");
const seconds = computed(() => Number((slot.value.frames / props.fps).toFixed(3)));
function resize(frames: number) {
  const next = props.sequence.slice();
  next[props.index] = { ...slot.value, frames: Math.max(1, Math.min(1800, frames)) };
  if (next[props.index].frames !== slot.value.frames) emit("change", next, props.index);
}
function duration(event: Event) {
  const el = event.target as HTMLInputElement;
  if (el.valueAsNumber > 0) resize(Math.round(el.valueAsNumber * props.fps));
  el.value = String(seconds.value);
}
function remove() {
  const next = props.sequence.filter((_, i) => i !== props.index);
  emit("change", next, Math.min(props.index, next.length - 1));
}
</script>

<template>
  <fieldset class="grid gap-3 text-xs border-t border-neutral-200 pt-3" data-testid="sequence-panel">
    <div class="flex gap-2 items-center flex-wrap">
      <b>{{ tx("镜头剪辑") }} · {{ slot.shot_id }}</b>
      <label>{{ tx("时长（秒）") }}
        <input class="font-mono border border-neutral-200 bg-white w-20 p-2" type="number" step="0.1"
          min="0" max="60" :value="seconds" data-testid="shot-duration" @change="duration" @keydown.enter="($event.target as HTMLInputElement).blur()" />
      </label>
      <button class="btn" data-testid="shorten" :disabled="slot.frames <= 1" @click="resize(slot.frames-1)">−1f</button>
      <button class="btn" data-testid="extend" :disabled="slot.frames >= 1800" @click="resize(slot.frames+1)">+1f</button>
      <span>{{ slot.frames }} {{ tx("帧") }}</span>
    </div>
    <div class="flex gap-2 items-center flex-wrap">
      <button class="btn" data-testid="move-prev" :disabled="!index" @click="emit('move', index, index-1)">← {{ tx("前移") }}</button>
      <button class="btn" data-testid="move-next" :disabled="index === sequence.length-1" @click="emit('move', index, index+1)">{{ tx("后移") }} →</button>
      <button class="btn" data-testid="delete-shot" :disabled="sequence.length===1" @click="remove">{{ tx("删除本镜") }}</button>
      <button class="underline ml-auto" data-testid="undo-sequence" :disabled="!undoable" @click="emit('undo')">{{ tx("撤销剪辑") }}</button>
    </div>
    <div class="flex gap-2">
      <select class="min-w-0 flex-1 p-2 border border-neutral-200 bg-white" v-model="origin"
        data-testid="insert-source" :aria-label="tx('选取原镜素材')">
        <option value="">{{ tx("本镜原素材") }}</option>
        <option v-for="s in masters" :key="s.shot_id" :value="s.shot_id">{{ s.shot_id }} · {{ s.scene_summary.replace(/（[0-9.]+ 秒）$/, "") }}</option>
      </select>
      <button class="btn" data-testid="insert-shot" :disabled="sequence.length>=32" @click="$emit('insert', origin || slot.origin_id)">
        ＋ {{ tx("插到本镜后") }}
      </button>
    </div>
    <p>{{ tx("新增镜头可换图或视频。字幕和声音保留原时间，片尾随总时长裁切或静音延长。") }}</p>
    <button class="btn border-amber-400" data-testid="preview-sequence" @click="emit('preview')">{{ tx("合成预览全片") }}</button>
  </fieldset>
</template>

<style scoped>
.btn { @apply border border-neutral-200 bg-white px-3 py-2 hover:border-amber-400; }
button:disabled { opacity: .45; cursor: not-allowed; }
</style>
