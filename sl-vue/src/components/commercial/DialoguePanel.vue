<script setup lang="ts">
import { computed } from "vue";
import RecordingInput from "./RecordingInput.vue";
import type { Changes, Cue, Dialogue, CaptionTimes, FramePair, Cut } from "@/api/commercial";
import { tx } from "@/i18n";
import CaptionTiming from "./CaptionTiming.vue";
import { clip, spans } from "./captionTiming";

const props = defineProps<{
  section: Cut; cut: Cut; times?: CaptionTimes; savedTimes?: CaptionTimes;
  cues: Cue[]; current?: Dialogue; fps: number; original?: Dialogue; disabled: boolean; pending: boolean;
}>();
const emit = defineEmits<{
  timing: [cue: Cue, ranges: FramePair[]]; edit: [value?: Dialogue]; listen: []; recording: [value: Changes["recordings"][string], digest: string];
  reset: [value?: Dialogue]; seek: [frame: number];
}>();
const value = computed<Dialogue>(() => props.current || { captions: {}, gain_db: 0, mute: false, take: "" });
const visible = computed(() => props.cues.filter(cue =>
  [undefined, props.times, props.savedTimes].some(times => clip(spans(times, props.section, cue), props.cut).length)));
function caption(c: Cue, text: string) {
  const captions = { ...value.value.captions };
  if (text === c.text) delete captions[c.id];
  else captions[c.id] = text;
  emit("edit", { ...value.value, captions });
}
</script>

<template>
  <fieldset class="grid gap-3 text-xs" :disabled="disabled">
    <div v-for="cue in visible" :key="cue.id" class="space-y-2">
      <CaptionTiming :key="cut.shot_id" :cue="cue" :cues="cues" :section="section" :cut="cut" :times="times"
        :original="savedTimes" :fps="fps" @seek="emit('seek', $event)" @edit="emit('timing', cue, $event)" />
      <div class="flex items-center gap-2">
        <input type="text" class="w-full border border-neutral-200 p-2 text-sm bg-white" maxlength="32"
          :data-testid="'caption-'+cue.id" :aria-label="tx('字幕') + ' ' + cue.id" :placeholder="tx('留空隐藏此段字幕')"
          :value="value.captions[cue.id] ?? cue.text" @input="caption(cue, ($event.target as HTMLInputElement).value)" />
        <button type="button" class="underline shrink-0" @click="caption(cue, cue.text)">{{ tx("恢复原字") }}</button>
      </div>
    </div>
    <div class="flex gap-2 items-center border-t border-neutral-200 pt-3">
      <label for="voice-db">{{ tx("旁白音量") }}</label>
      <input id="voice-db" class="min-w-0 flex-1" type="range" data-testid="voice-gain" min="-18" max="6"
        :disabled="value.mute" :value="value.gain_db" @input="emit('edit', { ...value, gain_db: Number(($event.target as HTMLInputElement).value) })" />
      <output class="font-mono">{{ value.gain_db > 0 ? '+' : '' }}{{ value.gain_db }} {{ tx("dB") }}</output>
      <label><input type="checkbox" data-testid="voice-mute" :checked="value.mute"
        @change="emit('edit', { ...value, mute: !value.mute, gain_db: 0 })" /> {{ tx("静音旁白") }}</label>
    </div>
    <div class="flex justify-between gap-2">
      <span>{{ value.take ? tx("已选替换录音") : tx("原旁白") }} · {{ tx("保留配乐和环境声") }}</span>
      <button v-if="value.take" class="underline" @click="emit('edit', { ...value, take: '', mute: false })">{{ tx("用回原声") }}</button>
    </div>
    <details v-if="!disabled" class="space-y-2">
      <summary class="cursor-pointer text-gold-700">{{ tx("替换本镜配音") }}</summary>
      <p>{{ tx("48 kHz、16 位 PCM WAV，录音从镜头开头播放，不超过本镜时长。") }}</p>
      <RecordingInput kind="voice" :disabled="disabled" @recording="(value, digest) => emit('recording', value, digest)" />
    </details>
    <div class="flex items-center flex-wrap gap-3">
      <button class="border border-gold-700 text-gold-700 px-3 py-2" data-testid="listen-shot" @click="emit('listen')">
        {{ pending ? tx("正在合成试听…") : tx("合成试听本镜") }}
      </button>
      <button class="underline" @click="emit('reset', original)">{{ tx("撤销本镜字音修改") }}</button>
      <button class="underline" @click="emit('reset')">{{ tx("恢复母版字幕和声音") }}</button>
    </div>
  </fieldset>
</template>
