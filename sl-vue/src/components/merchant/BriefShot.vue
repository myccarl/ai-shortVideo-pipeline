<script setup lang="ts">
import { computed, watch } from "vue";
import type { Draft, Media, Shot } from "@/api/brief";
import { tx } from "@/i18n";
import { mediaName, seconds, shotTypes } from "./brief";
import BriefMedia from "./BriefMedia.vue";
import BriefSeconds from "./BriefSeconds.vue";

const props = defineProps<{ orderId: string; shot: Shot; number: number; media: Media[]; voice: Draft["voice_mode"] }>();
const choices = computed(() => props.shot.source
  ? props.media.filter(m => m.kind === (props.shot.source === "clip" ? "clip" : "image")) : []);
const optionKey = (m: Pick<Media, "grant_id" | "media_id">) => m.grant_id + "/" + m.media_id;
const selected = computed(() => choices.value.find(m => optionKey(m) === optionKey(props.shot)));
const short = computed(() => props.shot.duration_ms - (props.shot.trim_end_ms - props.shot.trim_start_ms));

function pick(item?: Media) {
  const s = props.shot;
  s.grant_id = item?.grant_id || "";
  s.media_id = item?.media_id || "";
  s.trim_start_ms = 0;
  s.trim_end_ms = item?.kind === "clip" ? Math.min(item.duration_ms, s.duration_ms) : 0;
  s.keep_audio = false;
  s.framing = "";
  s.shortage = "reject";
  s.verified = false;
}
function update(e: Event) {
  const key = (e.target as HTMLSelectElement).value;
  pick(choices.value.find(m => optionKey(m) === key));
}
watch(() => [props.shot.visual, props.shot.framing, props.shot.trim_start_ms, props.shot.trim_end_ms,
  props.shot.duration_ms, props.shot.shortage, props.shot.keep_audio], () => { props.shot.verified = false; }, { flush: "sync" });
watch(() => [props.shot.trim_start_ms, props.shot.trim_end_ms, props.shot.duration_ms], () => {
  // Changing the selected interval invalidates prior freeze-frame consent.
  if (props.shot.shortage !== "reject") props.shot.shortage = "reject";
}, { flush: "sync" });
</script>

<template>
  <section class="min-w-0 border border-neutral-200 p-4 space-y-4" :data-testid="'shot-' + number">
    <header class="flex flex-wrap items-center justify-between gap-1">
      <h3>{{ tx("镜头 {0}", [number]) }}</h3>
      <span class="text-xs" :class="shot.source === 'ai' ? 'text-amber-700' : 'text-neutral-500'">
        {{ !shot.source ? tx("待选画面") : shot.source === "ai" ? tx("待生成 · 未采购") : tx("复用原件") }}
      </span>
    </header>
    <label>{{ tx("画面来源") }}
      <select v-model="shot.source" name="shot-source" @change="pick()">
        <option value="">{{ tx("请选择") }}</option>
        <option v-for="(name, key) in shotTypes" :key="key" :value="key">{{ name }}</option>
      </select>
    </label>
    <template v-if="shot.source">
      <label>{{ shot.source === "ai" ? tx("参考图") : tx("原始素材") }}
        <select name="shot-media" :value="selected ? optionKey(selected) : ''" @change="update">
          <option value="">{{ tx("请选择") }}</option>
          <option v-for="(item, i) in choices" :key="optionKey(item)" :value="optionKey(item)">
            {{ i + 1 }} · {{ mediaName(item) }} · {{ item.width }}×{{ item.height }}
          </option>
        </select>
      </label>
      <p v-if="shot.media_id && !selected" class="caution">{{ tx("原素材不可用，请核实授权后重新选择。") }}</p>
      <p v-else-if="!choices.length" class="hint">{{ shot.source === "clip" ? tx("请先从上方导入实拍。") : tx("请在工单登记商品、店景或道具的图片授权。") }}</p>
      <BriefMedia v-if="selected" :key="optionKey(selected)" :order-id="orderId" :item="selected" />
      <p v-if="shot.source === 'ai'" class="hint">{{ tx("此处只标记补景意图，不生成画面。") }}</p>
    </template>
    <label>{{ tx("画面描述") }}<textarea v-model="shot.visual" name="visual" rows="2" maxlength="500" /></label>
    <label v-if="voice !== 'visual'">{{ tx("口播") }}<textarea v-model="shot.narration" name="narration" rows="2" maxlength="500" /></label>
    <label>{{ tx("屏幕字") }}<input v-model="shot.caption" name="caption" maxlength="500" /></label>
    <BriefSeconds v-model="shot.duration_ms" name="duration" :label="tx('计划秒数')" />
    <template v-if="selected?.kind === 'clip'">
      <div class="grid grid-cols-2 gap-2">
        <BriefSeconds v-model="shot.trim_start_ms" name="trim-start" :label="tx('截取起点（秒）')" />
        <BriefSeconds v-model="shot.trim_end_ms" name="trim-end" :label="tx('截取终点（秒）')" />
      </div>
      <p v-if="shot.trim_end_ms <= shot.trim_start_ms || shot.trim_end_ms > selected.duration_ms || short < 0"
        class="caution">{{ tx("请把截取区间控制在原片与计划时长内。") }}</p>
      <label>{{ tx("竖屏构图") }}
        <select name="framing" v-model="shot.framing">
          <option value="">{{ selected.width * 16 !== selected.height * 9 ? tx("非 9:16 构图需明确选择") : tx("原构图") }}</option>
          <option value="fit">{{ tx("保留全幅并补边") }}</option>
          <option value="crop">{{ tx("裁切铺满竖屏") }}</option>
        </select>
      </label>
      <label v-if="short > 0">{{ tx("片段少 {0}", [seconds(short)]) }}
        <select name="shortage" v-model="shot.shortage">
          <option value="reject">{{ tx("拒绝补帧，停下核对") }}</option>
          <option value="freeze">{{ tx("同意定格尾帧补齐") }}</option>
        </select>
      </label>
      <label class="check" v-if="selected.has_audio"><input type="checkbox" v-model="shot.keep_audio" name="keep_audio" />{{ tx("保留环境音") }}</label>
    </template>
    <label class="check text-xs leading-5">
      <input type="checkbox" v-model="shot.verified" name="verified" :disabled="!selected || !shot.visual.trim()" />
      {{ tx("已核对形状、分量、商标与店内环境") }}
    </label>
  </section>
</template>
