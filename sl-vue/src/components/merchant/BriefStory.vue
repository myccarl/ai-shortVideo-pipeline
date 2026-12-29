<script setup lang="ts">
import { computed } from "vue";
import type { Draft, Media } from "@/api/brief";
import type { Grant } from "@/api/merchant";
import { tx } from "@/i18n";
import { voices } from "./brief";
import BriefClipImport from "./BriefClipImport.vue";
import BriefShot from "./BriefShot.vue";
import BriefSeconds from "./BriefSeconds.vue";

const props = defineProps<{ orderId: string; grants: Grant[]; media: Media[] }>();
const emit = defineEmits<{ upload: [grantId: string, file: File] }>();
const draft = defineModel<Draft>({ required: true });
const manual = computed(() => props.grants.filter(g => g.kind === "manual"));
function voiceChanged() {
  const d = draft.value;
  if (d.voice_mode !== "provided") d.voice_grant_id = "";
  if (d.voice_mode === "visual") for (const shot of d.shots) shot.narration = "";
}
</script>

<template>
  <section v-if="draft.path === 'existing'" class="space-y-5">
    <h3>{{ tx("已有成片来源") }}</h3>
    <p class="hint">{{ tx("只补录原稿编号、时长与授权。来源不全时保留未核实标记，不重写脚本或生成视频。") }}</p>
    <div class="fields split">
      <label>{{ tx("原稿编号") }}<input name="existing-ref" v-model="draft.existing_ref" maxlength="80" @input="draft.existing_verified = false" /></label>
      <label>{{ tx("原稿许可") }}
        <select name="existing-grant" v-model="draft.existing_grant_id" @change="draft.existing_verified = false">
          <option value="">{{ tx("未核实") }}</option>
          <option v-for="g in manual" :key="g.id" :value="g.id">{{ g.source_id }} · {{ g.evidence_ref }}</option>
        </select>
      </label>
      <BriefSeconds name="existing-duration" :label="tx('原稿时长（秒）')" v-model="draft.existing_duration_ms" @update:model-value="draft.existing_verified = false" />
    </div>
    <label class="check"><input type="checkbox" name="existing-verified" v-model="draft.existing_verified"
      :disabled="!draft.existing_ref || !draft.existing_grant_id || !draft.existing_duration_ms" />
      {{ tx("已逐项核实原稿来源、时长及许可") }}
    </label>
  </section>
  <section v-else class="space-y-5">
    <h3>{{ tx("三镜脚本") }}</h3>
    <div class="fields">
      <label>{{ tx("声音安排") }}
        <select name="voice-mode" v-model="draft.voice_mode" @change="voiceChanged">
          <option value="">{{ tx("请选择") }}</option>
          <option v-for="(name, key) in voices" :key="key" :value="key">{{ name }}</option>
        </select>
      </label>
      <label v-if="draft.voice_mode === 'provided'">{{ tx("配音许可") }}
        <select name="voice-grant" v-model="draft.voice_grant_id">
          <option value="">{{ tx("选择台账编号") }}</option>
          <option v-for="g in manual" :key="g.id" :value="g.id">{{ g.source_id }} · {{ g.evidence_ref }}</option>
        </select>
      </label>
      <BriefSeconds name="tail" v-model="draft.tail_ms" :label="tx('额外品牌片尾（秒）')" />
    </div>
    <p class="hint">{{ tx("纯画面按各镜计划时长展示屏幕字。切换为纯画面会清空口播。此处不会生成配音。") }}</p>
    <BriefClipImport :key="media.length" :grants="grants" :media="media" @upload="(id, file) => emit('upload', id, file)" />
    <div class="grid gap-3 lg:grid-cols-3">
      <BriefShot v-for="(shot, i) in draft.shots" :key="i" :order-id="orderId" :shot="shot" :media="media"
        :number="i + 1" :voice="draft.voice_mode" />
    </div>
  </section>
</template>
