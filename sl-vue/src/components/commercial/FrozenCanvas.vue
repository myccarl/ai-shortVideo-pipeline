<script setup lang="ts">
import { computed, onScopeDispose, ref, shallowRef } from "vue";
import { getVersion, type ReviewNote, type SourceShot, type Span, type Version } from "@/api/commercial";
import type { Scope } from "@/api/merchant";
import { tx } from "@/i18n";
import { SHOT_ROLE_LABELS } from "@/types/ecom";
import { clock, locate, missingNames, orderRoute, problem, sameUser, spanLabel, variantNames, versionTitle } from "./labels";
import MediaAsset from "./MediaAsset.vue";
import ReviewQueue from "./ReviewQueue.vue";
import ShotEditor from "./ShotEditor.vue";
import SourceSummary from "./SourceSummary.vue";

const props = defineProps<{ id: string; scope: Scope }>();
const source = shallowRef<Version>();
const error = ref("");
const cursor = ref(0);
const player = ref<InstanceType<typeof MediaAsset>>();
const tracks = computed(() => source.value ? locate(source.value.timeline, cursor.value, source.value.duration_ms) : []);
const active = computed(() => tracks.value.map(spanLabel).join(" + ") || tx("来源未核实"));
const selected = computed(() => tracks.value.find(t => t.shot_id)?.shot_id);
const shot = computed(() => source.value?.mode === "shots" ?
  source.value.shots.find(s => s.shot_id === selected.value) : undefined);
const sourceLabels = { clip: tx("原镜"), audio: tx("干声"), frame: tx("首帧"), part: tx("合成片段"), overlay: tx("叠字图层") };
const frameLabels = { first_frame: tx("已采用首帧"), backup: tx("备用图，未用作首帧"),
  regenerated: tx("补生图，未用于原镜"), unknown: tx("图片用途未核实") };
const methods = { footage: tx("实拍片段"), local_motion: tx("本机运镜"), references: tx("参考图生成"), image_to_video: tx("图生视频"),
  ken_burns: tx("静图运镜"), unknown: tx("生成方式未核实") };
const shotTypes: Record<string, string> = {
  hero: tx("商品主图"), scene: tx("场景"), detail: tx("细节特写"), cta: tx("下单卡"),
  motion: tx("商品动效"), part: tx("局部特写"), lifestyle: tx("穿搭场景"), fit: tx("版型展示"),
  local: tx("本机运镜"), product: tx("商品"), hook: tx("开场钩子"),
};
const shotRoles: Record<string, string> = { ...SHOT_ROLE_LABELS, shot: tx("镜头") };
const cameras: Record<string, string> = {
  push_in: tx("缓推"), pull_out: tx("拉远"), pan_left: tx("左移"), pan_right: tx("右移"), static: tx("固定机位"),
};
const fallbacks: Record<string, string> = {
  ken_burns: methods.ken_burns, budget_ken_burns: tx("预算不足，改用静图运镜"), budget_hero: tx("预算不足，改用主图"),
  budget_fit: tx("预算不足，改用全身图"), ref_scene_rejected: tx("参考场景未通过核对"), part_missing_fit: tx("未找到细节，改用全身图"),
  lifestyle_error_fit: tx("穿搭场景生成失败，改用全身图"), lifestyle_rejected_fit: tx("穿搭场景未通过核对，改用全身图"),
  i2v_error: tx("图生视频失败"), inconsistent: tx("画面不一致"),
};
const shotDetails = computed(() => {
  if (!shot.value) return "";
  const { scene_summary, camera, fallback } = shot.value;
  return [
    scene_summary,
    camera && (cameras[camera] || camera),
    fallback?.split("+").map(code => fallbacks[code] || code).join(" + "),
  ].filter(Boolean).join(" · ");
});
const frameRole = computed(() => {
  const row = shot.value;
  if (row?.frame_role === "first_frame" && (!row.frame || row.source_status?.frame !== "verified")) return "unknown";
  return row?.frame_role ?? "unknown";
});
const proofLabels = { verified: tx("已核实"), unverified: tx("未核实"), missing: tx("缺失"), mismatch: tx("与合成记录不符") };
let seq = 0;
// Revalidate the order and its production grants in active tabs and on return.
// A rejected check unmounts every player, aborting requests and revoking blobs.
function recheck() {
  if (!document.hidden && source.value) void load();
}
const timer = window.setInterval(recheck, 60_000);
document.addEventListener("visibilitychange", recheck);
onScopeDispose(() => {
  seq++;
  window.clearInterval(timer);
  document.removeEventListener("visibilitychange", recheck);
});
// Denial of any registered asset invalidates the open bundle, including
// the main player and pending downloads. Do not loop if the detail response
// races the failed media check. A successful manual retry can reopen it.
function denied(status: number) {
  if (!source.value) return;
  source.value = undefined;
  cursor.value = 0;
  seq++;
  if (status === 409) void load(true);
  else error.value = tx("来源不可用，请核对授权与文件。");
}
async function load(rechecking = false) {
  const token = ++seq;
  error.value = "";
  try {
    const data = await getVersion(props.id);
    if (token !== seq) return;
    if (data.project_id !== props.id || !sameUser(data, props.scope)) throw Error();
    if (!data.available) {
      source.value = undefined;
      cursor.value = 0;
      error.value = data.bundle_status === "damaged" ? tx("独立副本缺失或损坏，请核对备份，暂不可播放。") :
        tx("来源不可用，请核对授权与文件。");
      return;
    }
    if (rechecking) {
      error.value = tx("预览不可用，请重新核实原件及许可。");
      return;
    }
    if (source.value && source.value.fingerprint !== data.fingerprint) throw Error();
    source.value = data;
    return true;
  } catch (e) {
    if (token === seq) {
      source.value = undefined;
      cursor.value = 0;
      error.value = problem(e).message;
    }
  }
}
void load();

function seek(ms: number) {
  if (!source.value) return;
  cursor.value = Math.max(0, Math.min(ms, source.value.duration_ms));
  player.value?.seek(cursor.value);
}
const editor = ref<InstanceType<typeof ShotEditor>>();
function focusNote(note: ReviewNote, span: Span | undefined, edit: boolean) {
  const ms = note.start_ms === null ? null : Math.max(note.start_ms, span?.start_ms ?? 0);
  if (editor.value) editor.value.focusNote(ms, span?.shot_id, note.category, edit);
  else if (ms !== null) seek(ms);
}
function pickShot(item: SourceShot) {
  if (item.start_ms != null) seek(item.start_ms);
}
function pickSpan(item: Span) {
  seek(item.start_ms);
}
function asset(key: string | null) {
  if (key) return source.value?.assets[key]?.id;
}
</script>

<template>
  <div class="frozen max-w-7xl mx-auto min-w-0 space-y-4 text-sm" data-testid="commercial-canvas">
    <div v-if="error" role="alert" class="space-y-3">
      <p class="text-amber-700">{{ error }}</p>
      <button type="button" @click="load()" class="underline">{{ tx("重试") }}</button>
      <RouterLink to="/merchant" class="ml-4 underline">{{ tx("商家空间") }}</RouterLink>
    </div>
    <p v-else-if="!source">{{ tx("加载中…") }}</p>
    <template v-else>
      <header class="sticky top-0 z-10 bg-white border border-neutral-200 flex flex-wrap items-center justify-between gap-2 px-4 py-3">
        <div class="space-y-1 min-w-0">
          <h1 class="text-base font-bold">{{ tx("商业画布") }} · V{{ source.version }} · {{ variantNames[source.variant] }}</h1>
          <p class="text-xs text-neutral-500">
            {{ tx("工单") }} {{ source.order_id }} · {{ tx("脚本") }} V{{ source.brief_version }}
            <span v-if="source.parent_version"> · {{ tx("父版本") }} V{{ source.parent_version }}</span>
          </p>
        </div>
        <RouterLink :to="orderRoute(source.order_id)" class="text-gold-700 underline" data-testid="canvas-back">← {{ tx("回到工单") }}</RouterLink>
      </header>
      <ReviewQueue v-if="source.reviews?.length" :source="source" @focus-note="focusNote" />
      <ShotEditor ref="editor" v-if="source.editor" :key="source.editor.link_hash" :source="source" :editor="source.editor"
        :revalidate="load" @denied="denied" />
      <div v-else class="grid gap-4 lg:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)]">
        <section class="panel">
          <MediaAsset :revalidate="load" @denied="denied" :project="id" :asset="asset(source.final)" kind="final" :label="versionTitle(source) || tx('完整成片')"
            ref="player" @time="cursor = $event" />
          <div class="space-y-2">
            <p class="flex flex-wrap items-center justify-between gap-1">
              <span class="font-mono text-xs">{{ clock(cursor) }} / {{ clock(source.duration_ms) }}</span>
              <strong class="text-gold-700" data-testid="canvas-position">{{ active }}</strong>
            </p>
            <input class="w-full accent-amber-400" type="range" min="0" :max="source.duration_ms" step="1" :value="cursor"
              data-testid="canvas-seek" :aria-label="tx('成片时间轴')" @input="seek(Number(($event.target as HTMLInputElement).value))" />
            <div v-if="source.timeline.length" class="relative w-full h-2 bg-neutral-100" aria-hidden="true">
              <i v-for="(t,i) in source.timeline" :key="i" class="absolute h-full border-r border-neutral-50"
                :style="{ left: 100*t.start_ms/source.duration_ms+'%', width: 100*(t.end_ms-t.start_ms)/source.duration_ms+'%' }"
                :class="tracks.includes(t) ? 'bg-gold-300' : t.kind === 'shot' ? 'bg-neutral-400' : 'bg-neutral-600'" />
            </div>
            <div class="flex flex-wrap gap-2">
              <button type="button" v-for="(t,i) in source.timeline" :key="i" class="node" :aria-current="tracks.includes(t)"
                @click="pickSpan(t)">{{ spanLabel(t) }} · {{ clock(t.start_ms) }}</button>
            </div>
            <p v-if="source.timeline.some(t => t.estimated || t.kind === 'unknown' || t.kind === 'mixed')" class="hint">
              {{ tx("估算、交叠与来源未核实的区段仅供定位，不能用于精切或自动重拍。") }}
            </p>
          </div>
          <SourceSummary :source="source" class="border-t border-neutral-200 pt-3" />
          <p class="hint">{{ tx("来源任务") }} ·
            <RouterLink v-if="source.job_id" :to="{ name: 'ecom-job', params: { id: source.job_id } }" class="text-gold-700 underline">{{ source.job_id }} ↗</RouterLink>
            <span v-else>{{ tx("授权成片") }}</span>
          </p>
          <p class="hint">{{ tx("来源编号") }} · {{ source.source_id }} · {{ tx("新增费用") }} ¥0.00</p>
        </section>
        <section class="panel self-start">
          <template v-if="source.mode === 'shots' && source.shots.length">
            <h2 class="font-bold">{{ tx("镜头来源") }}</h2>
            <div class="flex flex-wrap items-center gap-2">
              <button v-for="s in source.shots" type="button" class="node" :key="s.shot_id" :aria-current="selected === s.shot_id"
                :data-testid="'canvas-shot-' + s.shot_id" @click="pickShot(s)">{{ s.shot_id }}</button>
              <span class="hint">→ {{ tx("完整成片") }} V{{ source.version }}</span>
            </div>
            <div v-if="shot" class="space-y-4" :key="shot.shot_id">
              <p>{{ [shot.shot_id, shotTypes[shot.type] || shot.type, shotRoles[shot.role] || shot.role].filter(Boolean).join(" · ") }}
                <small v-if="shot.start_ms != null && shot.end_ms != null" class="block mt-1 font-mono">{{ clock(shot.start_ms) }} – {{ clock(shot.end_ms) }} {{ shot.estimated ? tx("估算") : "" }}</small>
              </p>
              <p class="hint">{{ shotDetails }}</p>
              <p v-if="shot.missing.length" class="text-amber-700">{{ tx("缺失，相关操作已锁定") }} · {{ missingNames(shot.missing) }}</p>
              <div data-testid="canvas-source-status" class="text-xs">
                <p>{{ methods[shot.clip_method ?? "unknown"] }} · {{ frameLabels[frameRole] }}</p>
                <p v-if="!shot.source_verified" class="text-amber-700">{{ tx("来源未核实") }}</p>
                <div class="flex flex-wrap gap-2">
                  <span v-for="(status, track) in shot.source_status" :key="track"
                    :class="status === 'verified' ? 'text-neutral-500' : 'text-amber-700'">
                    <template v-if="track !== 'frame' || frameRole === 'first_frame'">
                      {{ sourceLabels[track] }} · {{ proofLabels[status ?? "unverified"] }}
                    </template>
                  </span>
                </div>
              </div>
              <div class="grid gap-3 sm:grid-cols-2">
                <MediaAsset :revalidate="load" @denied="denied" v-if="shot.frame" :project="id" :asset="asset(shot.frame)" kind="frame"
                  :label="frameRole === 'first_frame' ? tx('首帧') : frameLabels[frameRole]" />
                <MediaAsset :revalidate="load" @denied="denied" v-for="(key, i) in shot.reference_images" :key="key + i"
                  :project="id" :asset="asset(key)" kind="frame" :label="tx('实际参考图 {0}', [i + 1])" />
                <MediaAsset :revalidate="load" @denied="denied" v-if="shot.clip" :project="id" :asset="asset(shot.clip)" kind="clip" :label="tx('原镜')" />
              </div>
              <p class="hint" v-if="shot.freeze_ms || shot.trim_ms">{{ tx("定格") }} {{ shot.freeze_ms ?? 0 }} {{ tx("ms") }} · {{ tx("裁短") }} {{ shot.trim_ms ?? 0 }} {{ tx("ms") }}</p>
              <MediaAsset :revalidate="load" @denied="denied" v-if="shot.audio" :project="id" :asset="asset(shot.audio)" kind="audio" :label="tx('干声')" />
              <dl class="grid gap-3">
                <div><dt>{{ tx("旁白") }}</dt>
                  <dd v-if="shot.narration">{{ shot.narration }}</dd>
                  <dd v-else-if="shot.script_narration" class="text-amber-700">
                    {{ tx("仅脚本文字，未核实口播") }} · {{ shot.script_narration }}
                  </dd>
                  <dd v-else>—</dd>
                </div>
                <div data-testid="canvas-rendered">
                  <dt>{{ tx("成片屏幕字") }}</dt>
                  <dd v-if="shot.onscreen_status === 'verified'" class="whitespace-pre-line">{{ shot.onscreen_text || tx("无") }}</dd>
                  <dd v-else class="text-amber-700 whitespace-pre-line">
                    <template v-if="shot.onscreen_status === 'derived'">{{ tx("按记录推断，需复核") }} · {{ shot.onscreen_text }}</template>
                    <template v-else>{{ tx("未核实") }}</template>
                  </dd>
                </div>
                <div data-testid="canvas-script-text"><dt>{{ tx("脚本屏幕字") }}</dt>
                  <dd>{{ (shot.onscreen_status ? shot.script_onscreen_text : shot.onscreen_text) || '—' }}</dd></div>
                <div data-testid="canvas-voice">
                  <dt>{{ tx("音色") }} / {{ tx("语速") }} / {{ tx("风格") }}</dt>
                  <dd>{{ shot.voice || shot.voice_type || tx("未核实") }} / {{ shot.speed ?? tx("未核实") }} / {{ shot.style === "" ? tx("默认") : shot.style ?? tx("未核实") }}</dd>
                  <dd class="hint">{{ shot.voice_source === "synthesized" ? tx("本镜合成")
                    : shot.voice_source === "reused" ? tx("复用干声") : tx("配音来源未核实") }}</dd>
                </div>
              </dl>
              <details v-if="shot.overlay">
                <summary class="cursor-pointer text-gold-700">{{ tx("叠字图层") }}</summary>
                <MediaAsset :revalidate="load" @denied="denied" :project="id" :asset="asset(shot.overlay)" kind="frame" :label="tx('叠字图层')" />
              </details>
              <details v-if="shot.word_timestamps?.length">
                <summary class="cursor-pointer text-gold-700">{{ tx("字幕时间戳") }}</summary>
                <p v-if="!shot.word_timing_verified" class="hint">{{ tx("原始时间记录，未核实与成片的偏移。") }}</p>
                <div class="mt-2 max-h-44 overflow-y-auto">
                  <p v-for="(word,i) in shot.word_timestamps" :key="i">{{ word.word }} · {{ clock(word.start_ms) }} – {{ clock(word.end_ms) }}</p>
                </div>
              </details>
            </div>
            <div v-else class="space-y-1" data-testid="canvas-layer">
              <h3 class="font-medium">{{ active }}</h3>
              <template v-if="tracks.some(t => t.kind === 'card') && source.card">
                <p>{{ [source.card.name, source.card.price, source.card.note, source.card.cta].filter(Boolean).join(" · ") }}</p>
                <p v-for="(point,i) in source.card.points" :key="i">{{ point.key }} {{ point.text }}</p>
              </template>
              <p v-else-if="tracks.some(t => t.kind === 'brand')">{{ source.brand?.kit_name }}</p>
            </div>
          </template>
          <template v-else>
            <h2 class="font-bold">{{ tx("独立整片") }} · V{{ source.version }}</h2>
            <p>{{ tx("本稿仅可查看。请回到工单，选择制作授权后上传人工修改的新版 MP4。") }}</p>
          </template>
          <details v-if="source.cover">
            <summary class="cursor-pointer text-gold-700">{{ tx("封面") }}</summary>
            <MediaAsset :revalidate="load" @denied="denied" :project="id" :asset="asset(source.cover)" kind="frame" :label="tx('封面')" />
          </details>
        </section>
      </div>
    </template>
  </div>
</template>

<style scoped>
.frozen { overflow-wrap: anywhere; }
.panel { @apply min-w-0 p-4 border border-neutral-200 bg-white space-y-4; }
.node { @apply py-2 px-3 text-xs border border-neutral-200 hover:bg-neutral-50; }
.node[aria-current=true] { @apply text-gold-700 border-gold-700; }
.hint, dt { @apply text-xs text-neutral-500; }
</style>
