<script setup lang="ts">
import { tx } from "@/i18n";
import type { StoryMode, StoryVoice } from "@/api/effectsApi";

defineProps<{ voices: Record<StoryVoice,string>; modes: Record<string,string> }>();
const voice = defineModel<StoryVoice>("voice", {required: true});
const mode = defineModel<StoryMode>("mode", {required: true});
</script>

<template>
  <div class="languages">
    <label>{{tx("口播语言")}}
      <select v-model="voice" data-testid="voice">
        <option v-for="(label, key) in voices" :key="key" :value="key">{{label}}</option>
      </select>
    </label>
    <label>{{tx("字幕语言")}}
      <select v-model="mode" data-testid="subtitles">
        <option v-for="(label, key) in modes" :key="key" :value="key">{{label}}</option>
      </select>
    </label>
  </div>
</template>

<style scoped>
.languages{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,260px),1fr));gap:14px;margin:16px 0 22px}
label{display:grid;gap:6px;min-width:0;color:#bcc8dc;font-size:14px}
select{background:#0a1120;color:white;border:1px solid #34415a;border-radius:5px;padding:12px;font-size:15px;width:100%}
select:focus-visible{outline:2px solid #e4ca96}
</style>
