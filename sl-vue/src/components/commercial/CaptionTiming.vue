<script setup lang="ts">
import { computed, ref } from "vue";
import type { CaptionTimes, Cue, Cut, FramePair } from "@/api/commercial";
import { tx } from "@/i18n";
import { clock } from "./labels";
import { clip, replaceInside, sameTimes, spans } from "./captionTiming";

const props = defineProps<{
  cue: Cue; cues: Cue[]; section: Cut; cut: Cut; times?: CaptionTimes; original?: CaptionTimes; fps: number;
}>();
const emit = defineEmits<{ edit: [ranges: FramePair[]]; seek: [frame: number] }>();
const source = computed(() => spans(props.times, props.section, props.cue));
const visible = computed(() => clip(source.value, props.cut));
const baseline = computed(() => clip(spans(undefined, props.section, props.cue), props.cut));
const saved = computed(() => clip(spans(props.original, props.section, props.cue), props.cut));
const fields = [["start", tx("开始")], ["end", tx("结束")], ["duration", tx("显示时长")]] as const;
const at = (f: number) => clock(f * 1000 / props.fps);
const seconds = (f: number) => Number((f / props.fps).toFixed(3));
const error = ref("");

function update(rows: FramePair[]) {
  const next = replaceInside(source.value, props.cut, rows);
  let end = props.section.start_frame;
  const ordered = props.cues.every(cue => {
    const ranges = cue.id === props.cue.id ? next : spans(props.times, props.section, cue);
    return ranges.every(([a, b]) => {
      const valid = a >= end && b <= props.section.end_frame;
      end = b;
      return valid;
    });
  });
  if (!ordered) {
    error.value = tx("字幕不能重叠或超出原时间段，请先调整相邻字幕。");
    return;
  }
  error.value = "";
  emit("edit", next);
}
function change(index: number, field: string, event: Event) {
  const input = event.target as HTMLInputElement;
  const [a, b] = visible.value[index];
  const f = Math.round(input.valueAsNumber * props.fps);
  input.value = String(seconds(field === "start" ? a : field === "end" ? b : b-a));
  if (!Number.isFinite(f)) return;
  const row: FramePair = [field === "start" ? f : a, field === "duration" ? a+f : field === "end" ? f : b];
  if (row[0] < props.cut.start_frame || row[1] > props.cut.end_frame || row[0] >= row[1]) {
    error.value = tx("请在本段内调整，至少保留一帧。");
    return;
  }
  const next = visible.value.slice();
  next[index] = row;
  update(next);
}
</script>

<template>
  <div class="space-y-1" :data-testid="'timing-'+section.shot_id+'-'+cue.id">
    <div v-for="([a,b], index) in visible" :key="index" class="space-y-1">
      <div class="flex items-center gap-2">
        <button type="button" class="font-mono text-gold-700" @click="emit('seek', a)">{{ at(a) }} – {{ at(b) }}</button>
        <span class="text-neutral-500">{{ tx("{0} 帧", [b-a]) }}</span>
        <span v-if="cue.crossing || cue.start_frame < cut.start_frame || cue.end_frame > cut.end_frame">{{ tx("跨镜，仅改本段") }}</span>
      </div>
      <div class="grid grid-cols-3 gap-2">
        <label v-for="([key, label], k) in fields" :key="key" class="min-w-0">
          {{ label }} ({{ tx("秒") }})
          <input type="number" class="w-full mt-1 p-1.5 border border-neutral-200 font-mono bg-white"
            :data-testid="'caption-'+key+'-'+cue.id" :step="1/fps" :value="seconds([a,b,b-a][k])"
            @change="change(index, key, $event)" @keydown.enter="($event.target as HTMLInputElement).blur()" />
        </label>
      </div>
    </div>
    <div class="flex gap-3 items-center">
      <button v-if="!sameTimes(visible, saved)" class="underline" type="button"
        :data-testid="'caption-time-undo-'+cue.id" @click="update(saved)">{{ tx("撤销调时") }}</button>
      <button v-if="!sameTimes(saved, baseline) && !sameTimes(visible, baseline)" class="underline" type="button"
        :data-testid="'caption-time-reset-'+cue.id" @click="update(baseline)">{{ tx("恢复原时间") }}</button>
    </div>
    <p v-if="error" role="alert" class="text-amber-700">{{ error }}</p>
  </div>
</template>
