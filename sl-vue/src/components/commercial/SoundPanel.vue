<script setup lang="ts">
import type { Changes, ShotEffect } from "@/api/commercial";
import { tx } from "@/i18n";
import RecordingInput from "./RecordingInput.vue";

defineProps<{
  music: boolean; gain: number; muted: boolean; effect?: ShotEffect; frames: number; fps: number;
  disabled: boolean; pending: boolean; original?: ShotEffect;
}>();
const emit = defineEmits<{
  level: [db: number, muted: boolean]; edit: [effect?: ShotEffect]; reset: [];
  recording: [value: Changes["recordings"][string], digest: string]; listen: [all: boolean];
}>();
</script>

<template>
  <fieldset class="grid gap-3 text-xs" :disabled="disabled">
    <template v-if="music">
      <div class="flex items-center justify-between">
        <b>{{ tx("全片配乐") }}</b>
        <button class="underline" data-testid="music-reset" @click="emit('level', 0, false)">{{ tx("恢复原配乐音量") }}</button>
      </div>
      <div class="flex gap-3 items-center">
        <input type="range" class="flex-1 min-w-0" min="-30" max="6" data-testid="music-gain" :aria-label="tx('全片配乐')"
          :value="gain" :disabled="muted" @input="emit('level', Number(($event.target as HTMLInputElement).value), false)" />
        <output class="font-mono">{{ gain }} {{ tx("dB") }}</output>
        <label><input type="checkbox" data-testid="music-mute" :checked="muted" @change="emit('level', gain, !muted)" /> {{ tx("静音配乐") }}</label>
      </div>
    </template>
    <p v-else>{{ tx("未登记独立配乐，保留原底声。") }}</p>
    <div class="flex items-center gap-3 border-t border-neutral-200 pt-3">
      <b class="mr-auto">{{ tx("本镜音效") }}<span v-if="effect" class="text-gold-700"> ✓</span></b>
      <button v-if="original" class="underline" data-testid="effect-reset" @click="emit('reset')">{{ tx("恢复已存音效") }}</button>
      <button v-if="effect" class="underline" data-testid="effect-remove" @click="emit('edit')">{{ tx("移除音效") }}</button>
    </div>
    <template v-if="effect">
      <label class="flex gap-2 items-center">{{ tx("音效音量") }}
        <input class="flex-1 min-w-0" type="range" data-testid="effect-gain" min="-48" max="6" :value="effect.gain_db"
          @input="emit('edit', { ...effect, gain_db: Number(($event.target as HTMLInputElement).value) })" />
        <output class="font-mono">{{ effect.gain_db }} {{ tx("dB") }}</output>
      </label>
      <label class="flex gap-2 items-center">{{ tx("镜内起点") }}
        <input class="flex-1 min-w-0" type="range" data-testid="effect-offset" min="0" :max="frames-1" :value="effect.offset_frames"
          @input="emit('edit', { ...effect, offset_frames: Number(($event.target as HTMLInputElement).value) })" />
        <output class="font-mono">{{ tx("{0} 秒", [(effect.offset_frames / fps).toFixed(2)]) }} · {{ tx("{0}f", [effect.offset_frames]) }}</output>
      </label>
    </template>
    <p v-else>{{ tx("本镜未加音效") }}</p>
    <div v-if="!disabled" class="space-y-2">
      <p>{{ tx("选择 48 kHz、16 位 PCM WAV 添加或替换。音效随镜头移动，到镜尾淡出。") }}</p>
      <RecordingInput kind="effect" :disabled="disabled" @recording="(file, digest) => emit('recording', file, digest)" />
    </div>
    <div class="flex flex-wrap gap-2">
      <button class="border border-gold-700 text-gold-700 px-3 py-2" data-testid="sound-shot" @click="emit('listen', false)">
        {{ pending ? tx("正在合成试听…") : tx("合成试听本镜") }}
      </button>
      <button class="border border-neutral-200 px-3 py-2" data-testid="sound-all" @click="emit('listen', true)">{{ tx("合成预览全片") }}</button>
    </div>
  </fieldset>
</template>
