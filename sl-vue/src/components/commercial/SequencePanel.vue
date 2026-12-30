<script setup lang="ts">
import { computed, ref } from "vue";
import { sceneLabel } from "@/utils/time";
import { transitionNames } from "./labels";
import type { Cut, Slot, Transition } from "@/api/commercial";
import { tx } from "@/i18n";

const props = defineProps<{ sequence: Slot[]; masters: Cut[]; index: number; fps: number; undoable: boolean }>();
const emit = defineEmits<{ change: [slots: Slot[], index: number]; undo: []; preview: [target: string]; insert: [source: string]; move: [from: number, to: number] }>();
const slot = computed(() => props.sequence[props.index]);
const following = computed(() => props.sequence[props.index + 1]);
const maxFrames = computed(() => Math.min(slot.value.frames, following.value?.frames ?? 0));
const origin = ref("");
function transition(effect: string, frames = slot.value.transition?.frames ?? Math.round(.3 * props.fps)) {
  const next = props.sequence.slice();
  const item = { ...slot.value };
  if (!effect) delete item.transition;
  else item.transition = { effect: effect as Transition["effect"], frames: Math.min(maxFrames.value, Math.max(1, frames)) };
  next[props.index] = item;
  emit("change", next, props.index);
}
function transitionDuration(event: Event) {
  const el = event.target as HTMLInputElement;
  const t = slot.value.transition!;
  const frames = Math.round(el.valueAsNumber * props.fps);
  if (frames > 0 && frames !== t.frames) transition(t.effect, frames);
  el.value = String(Number((t.frames / props.fps).toFixed(3)));
}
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
      <button class="btn" data-testid="shorten" :disabled="slot.frames <= 1" @click="resize(slot.frames-1)">−{{ tx("{0}f", [1]) }}</button>
      <button class="btn" data-testid="extend" :disabled="slot.frames >= 1800" @click="resize(slot.frames+1)">+{{ tx("{0}f", [1]) }}</button>
      <span>{{ tx("{0} 帧", [slot.frames]) }}</span>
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
        <option v-for="s in masters" :key="s.shot_id" :value="s.shot_id">{{ s.shot_id }} · {{ sceneLabel(s.scene_summary) }}</option>
      </select>
      <button class="btn" data-testid="insert-shot" :disabled="sequence.length>=32" @click="$emit('insert', origin || slot.origin_id)">
        ＋ {{ tx("插到本镜后") }}
      </button>
    </div>
    <div v-if="following" class="grid gap-2 border-y border-neutral-200 py-3">
      <div class="flex items-center flex-wrap gap-2">
        <b>{{ tx("转场") }} · {{ slot.shot_id }} → {{ following.shot_id }}</b>
        <select class="flex-1 min-w-0 p-2 border border-neutral-200 bg-white" data-testid="transition-effect"
          :aria-label="tx('转场效果')" :value="slot.transition?.effect ?? ''"
          @change="transition(($event.target as HTMLSelectElement).value)">
          <option value="">{{ tx("硬切") }}</option>
          <option v-for="(label,key) in transitionNames" :key="key" :value="key">{{ label }}</option>
        </select>
        <button class="btn" data-testid="preview-transition" @click="emit('preview', 'join-'+slot.shot_id)">{{ tx("预览转场") }}</button>
      </div>
      <div v-if="slot.transition" class="flex flex-wrap items-center gap-2">
        <label>{{ tx("转场时长（秒）") }}
          <input type="number" class="font-mono border border-neutral-200 bg-white w-20 p-2" data-testid="transition-seconds"
            min="0" :max="maxFrames/fps" step="0.1" :value="Number((slot.transition.frames/fps).toFixed(3))"
            @change="transitionDuration" @keydown.enter="($event.target as HTMLInputElement).blur()" />
        </label>
        <button class="btn" data-testid="transition-minus" :disabled="slot.transition.frames<=1"
          @click="transition(slot.transition.effect,slot.transition.frames-1)">−{{ tx("{0}f", [1]) }}</button>
        <button class="btn" data-testid="transition-plus" :disabled="slot.transition.frames>=maxFrames"
          @click="transition(slot.transition.effect,slot.transition.frames+1)">+{{ tx("{0}f", [1]) }}</button>
        <span>{{ tx("{0} 帧", [slot.transition.frames]) }} · {{ tx("片长不变") }}</span>
      </div>
    </div>
    <p v-else>{{ tx("末镜没有转场。") }}</p>
    <p>{{ tx("音效跟随镜头，字幕、旁白和配乐保留原时间。") }}</p>
    <button class="btn border-amber-400" data-testid="preview-sequence" @click="emit('preview', 'all')">{{ tx("合成预览全片") }}</button>
  </fieldset>
</template>

<style scoped>
.btn { @apply border border-neutral-200 bg-white px-3 py-2 hover:border-amber-400; }
button:disabled { opacity: .45; cursor: not-allowed; }
</style>
