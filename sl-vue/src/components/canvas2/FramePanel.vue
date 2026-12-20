<script setup lang="ts">
// 画布底部面板（选中首帧节点时）：先出几张首帧并排挑，挑好再拍视频。
// 图比视频便宜得多：先把画面挑对，是最省钱的画质提升。
import { computed, ref, watch } from "vue";
import ApprovalNotice from "./ApprovalNotice.vue";
import { buildAuthorizedAssetUrl } from "@/api/webApi";
import type { StudioShot } from "@/components/studio/studioTypes";

const props = defineProps<{
  shot: StudioShot;
  submitting: boolean;
  /** 这一镜是不是排在后面、可能接上一镜结尾拍：挑了图就不接了 */
  afterFirst: boolean;
}>();

const emit = defineEmits<{
  (e: "make", n: number, note: string, blind?: boolean, extra?: number): void;
  (e: "veto", value: boolean): void;
  (e: "present", index: number, stage: "frame", order: number[]): void;
  (e: "pick", n: number): void;
  (e: "close"): void;
}>();

const COUNTS = [1, 2, 3, 4] as const;
const count = ref(1);
const blind = ref(false);
const extra = ref(false);
const note = ref("");
const confirming = ref(false);
const fixedOrder = ref<number[] | null>(null);

watch(
  () => props.shot.index,
  () => {
    note.value = "";
    fixedOrder.value = null;
    blind.value = false;
    count.value = 1;
    extra.value = false;
    confirming.value = false;
  },
);

const options = computed(() => props.shot.raw.frame_options ?? []);
const picked = computed(() => props.shot.raw.frame_pick ?? 0);
const pickable = computed(() => !!props.shot.raw.frame_pickable);
const unit = computed(() => props.shot.raw.frame_unit_cost_cny ?? 0);
const reviewUnit = computed(() => props.shot.raw.frame_review_unit_cny ?? 0);
const cost = computed(() => (unit.value + reviewUnit.value) * count.value);
const rank = computed(() => props.shot.raw.frame_ranking);
const batch = computed(() => props.shot.raw.frame_batch);
const modern = computed(() => options.value.some(o => o.candidate_id || o.evaluation));
const displayed = computed(() => {
  const order = fixedOrder.value;
  if (!order) return options.value;
  const position = (n: number) => order.includes(n) ? order.indexOf(n) : order.length + n;
  return [...options.value].sort((a, b) => position(a.n) - position(b.n));
});

watch(
  () => props.shot.raw.selection_tracking && pickable.value
    ? [props.shot.index, ...displayed.value.map(o => [o.n, o.candidate_id, o.stale].join("/"))].join("|")
    : "",
  key => {
    if (key && displayed.value.length) emit("present", props.shot.index, "frame", displayed.value.map(o => o.n));
  },
  { immediate: true, flush: "post" },
);

function toggleOrder() {
  // A snapshot, so late scores cannot move a button under the pointer.
  fixedOrder.value = fixedOrder.value ? null : [...(rank.value?.order ?? [])];
}

const allowExtra = computed(() => {
  const p = props.shot.raw.approval?.frame;
  return p?.mode === "auto" && !p.veto && !blind.value && !props.shot.raw.frame_blind &&
    !picked.value && count.value >= 2 && cost.value > 0 && p.extra >= Number(cost.value.toFixed(2));
});
watch([note, cost, blind, extra, allowExtra], () => { confirming.value = false; });
/** 自动打分最高的那张（仅供参考） */
const bestN = computed(() => {
  if (props.shot.raw.frame_blind) return 0;
  if (modern.value) return rank.value?.recommended ?? 0;
  let best: { n: number; score: number } | null = null;
  for (const o of options.value) {
    if (o.stale || o.score == null || o.artifact) continue;
    if (!best || o.score > best.score) best = { n: o.n, score: o.score };
  }
  return best?.n ?? 0;
});

function make(): void {
  if (!confirming.value) {
    confirming.value = true;
    return;
  }
  confirming.value = false;
  if (extra.value && allowExtra.value) emit("make", count.value, note.value.trim(), false, Number(cost.value.toFixed(2)));
  else if (!options.value.length && blind.value) emit("make", count.value, note.value.trim(), true);
  else emit("make", count.value, note.value.trim());
  note.value = "";
  extra.value = false;
}
</script>

<template>
  <div
    class="pointer-events-auto w-full max-w-[760px] max-h-[70vh] overflow-y-auto rounded-2xl bg-white/95 backdrop-blur border border-black/10 shadow-[0_12px_40px_rgba(0,0,0,0.12)] p-3.5 space-y-2.5"
    data-testid="cv-frame-panel"
    @keydown.stop
  >
    <div class="flex flex-wrap items-center gap-2 text-xs text-neutral-500">
      <span class="text-sm font-semibold text-neutral-800">镜头 {{ shot.no }} · 首帧</span>
      <span v-if="shot.raw.frame_pick_stale" class="text-rose-700">#{{ picked }} 已失效</span>
      <span v-else-if="picked">用第 {{ picked }} 张拍</span>
      <span v-else>自动出图</span>
      <button v-if="picked && pickable" type="button" class="text-blue-700" :disabled="submitting" @click="emit('pick', 0)">取消选择</button>
      <button type="button" class="ml-auto w-6 h-6 rounded-full hover:bg-black/5" title="关闭" @click="emit('close')">✕</button>
    </div>

    <p class="text-[12px] text-neutral-500 leading-relaxed">
      出图约 ¥{{ unit.toFixed(2) }} / 张<span v-if="reviewUnit">，评审另计约 ¥{{ reviewUnit.toFixed(2) }} / 张</span>。
      <template v-if="afterFirst">挑了图，这一镜就不接上一镜的结尾画面，衔接处改为转场。</template>
    </p>

    <ApprovalNotice stage="frame" :policy="shot.raw.approval?.frame" @veto="emit('veto', $event)" />
    <label v-if="allowExtra && pickable" class="block text-xs">
      <input type="checkbox" v-model="extra" /> 低分时最多再出一轮，额外上限 ¥{{ cost.toFixed(2) }}，两轮共计最多 ¥{{ (2*cost).toFixed(2) }}
    </label>
    <div aria-live="polite" class="text-xs space-y-1">
      <p v-if="batch?.status === 'generating'">正在生成首帧…</p>
      <p v-if="batch?.status === 'scoring'" role="status">首帧评分中，结果仅供参考…</p>
      <p v-if="batch?.status === 'failed'" class="text-rose-700">本批生成失败，请检查参考图或稍后重试。</p>
      <p v-if="batch?.failed?.length" class="text-rose-700">未生成图片 · #{{ batch.failed.join("、#") }}，编号保留</p>
      <p v-if="shot.raw.frame_inputs_stale" class="text-amber-800">商品参考已变化，请先同步项目商品。历史图片仍可查看。</p>
      <p v-if="pickable && shot.raw.frame_suggestion === 2" class="text-blue-700">试点建议选 2 张作对比，可自行调整。</p>
      <label v-if="pickable && !options.length && shot.raw.selection_tracking && rank" class="flex gap-2 items-center text-neutral-700">
        <input v-model="blind" type="checkbox" data-testid="cv-blind" />
        本镜盲选 · 按编号展示，隐藏推荐和分数。首次出图后固定。
      </label>
      <p v-if="shot.raw.frame_blind" class="text-indigo-800 font-medium">盲选中 · 请根据画面自行判断，分数和推荐已隐藏</p>
      <div v-if="modern && rank && !shot.raw.frame_blind" class="flex flex-wrap gap-2 items-center rounded-lg px-2.5 py-2 bg-emerald-50 text-emerald-900">
        <strong v-if="bestN">推荐 #{{ bestN }} · 合格候选中综合分最高</strong>
        <strong v-else-if="rank.tied.length">#{{ rank.tied.join("、#") }} 并列，请手动选择</strong>
        <strong v-else>暂无可推荐图片，请人工确认</strong>
        <span v-if="rank.order.length">合格顺序 #{{ rank.order.join(" › #") }}</span>
        <button v-if="rank.order.length || fixedOrder" class="ml-auto underline underline-offset-2" type="button" data-testid="cv-frame-sort" @click="toggleOrder">{{ fixedOrder ? "恢复编号" : "按推荐排序" }}</button>
      </div>
    </div>

    <div v-if="options.length" class="grid grid-cols-2 sm:grid-cols-4 gap-2" data-testid="cv-frame-options">
      <button
        v-for="o in displayed"
        :key="o.candidate_id || o.n"
        type="button"
        :disabled="submitting || !pickable || o.stale"
        :aria-pressed="o.n === picked"
        :class="[
          'relative min-w-0 flex flex-col rounded-xl overflow-hidden border-2 bg-neutral-50 text-left disabled:cursor-default focus-visible:outline-blue-600',
          o.n === picked ? 'border-[#0b57d0] ring-2 ring-[#0b57d0]/20' : 'border-transparent hover:border-black/20',
        ]"
        :title="o.note ? `补充：${o.note}` : ''"
        :data-testid="`cv-frame-option-${o.n}`"
        @click="emit('pick', o.n === picked ? 0 : o.n)"
      >
        <img :src="buildAuthorizedAssetUrl(o.url)" :alt="'首帧 #' + o.n" class="w-full aspect-square object-contain block bg-neutral-100" draggable="false" />
        <span class="absolute left-1 top-1 px-1.5 rounded-full bg-black/55 text-white text-[10px]">#{{ o.n }}</span>
        <span v-if="o.n === picked" class="absolute right-1 top-1 px-1.5 rounded-full bg-[#0b57d0] text-white text-[10px]">已挑</span>
        <span v-else-if="o.n === bestN" class="absolute right-1 top-1 px-1.5 rounded-full bg-emerald-700 text-white text-[10px]">{{ modern ? "推荐" : "旧版推荐" }}</span>
        <span class="w-full px-2 py-1.5 text-[11px] leading-relaxed text-neutral-600 break-words">
          <strong v-if="o.stale" class="block text-amber-800">历史图片 · 输入已过期</strong>
          <span v-if="shot.raw.frame_blind">盲选候选 #{{ o.n }}</span>
          <template v-else-if="o.evaluation">
            <strong v-if="o.evaluation.status === 'manual'" class="block text-amber-800">待人工确认</strong>
            <strong v-else-if="o.evaluation.status === 'blocked'" class="block text-rose-700">不推荐</strong>
            <strong v-if="o.evaluation.total != null" class="block text-neutral-900">综合 {{ o.evaluation.total }} / 100</strong>
            <span v-for="p in o.evaluation.products" :key="p.id" class="block">{{ p.title }} · {{ p.score ?? "未核实" }}</span>
            <span class="block">图文 {{ o.evaluation.match ?? "—" }} · 质量 {{ o.evaluation.quality ?? "—" }}</span>
            <span v-if="o.evaluation.character != null" class="block">人物 {{ o.evaluation.character }}</span>
            <span :class="o.evaluation.status === 'blocked' ? 'text-rose-700' : ''">{{ o.evaluation.reasons.join("，") }}</span>
            <span v-if="o.evaluation.model === 'fixture'" class="block text-neutral-500">模拟评审</span>
            <span v-if="o.evaluation.source === 'cache'" class="block">复用评审 · ¥0</span>
          </template>
          <span v-else>{{ o.candidate_id ? "评审已关闭" : "旧版候选" }}{{ o.artifact ? " · 疑似有字" : "" }}</span>
          <span v-if="o.note" class="block">补充要求 · {{ o.note }}</span>
        </span>
      </button>
    </div>
    <details v-if="modern && rank && !shot.raw.frame_blind" class="text-[11px] text-neutral-600">
      <summary class="cursor-pointer">评分规则和评审费用</summary>
      <p>逐件核对商品，全部达标后按商品还原 50%、图文 30%、质量 20% 排序。无商品时按图文 60%、质量 40% 排序。</p>
      <p v-for="o in options.filter(o => o.evaluation)" :key="o.n">
        #{{ o.n }} · {{ o.evaluation?.model }} / {{ o.evaluation?.rule_version }} · {{ o.evaluation?.elapsed_ms }} ms · 估算 ¥{{ o.evaluation?.estimated_cny }}
        · {{ o.evaluation?.actual_cny == null ? "暂无可核实账单" : "本次评审 ¥" + o.evaluation.actual_cny }}
      </p>
    </details>
    <div v-if="options.length && pickable" class="text-[11px] text-neutral-400">
      点一张就用它拍。再点一次取消，回到自动出图。挑选不花钱。
    </div>

    <div v-if="pickable" class="flex flex-wrap items-center gap-2">
      <input
        v-model="note"
        type="text"
        maxlength="300"
        placeholder="补充画面要求（可不填），比如：暖色、近景、商品放正中"
        class="flex-1 min-w-[200px] rounded-full border border-black/10 px-3 py-1.5 text-xs outline-none focus:border-[#0b57d0]"
        data-testid="cv-frame-note"
      />
      <div class="flex items-center rounded-full bg-neutral-100 p-0.5 text-xs">
        <button
          v-for="c in COUNTS"
          :key="c"
          type="button"
          :class="['px-2.5 py-1 rounded-full', c === count ? 'bg-white shadow-sm text-neutral-900' : 'text-neutral-500']"
          @click="count = c; confirming = false"
        >{{ c }} 张</button>
      </div>
      <button
        type="button"
        :disabled="submitting || shot.raw.frame_inputs_stale"
        :class="['px-3 py-1.5 rounded-full text-xs text-white disabled:opacity-40', confirming ? 'bg-orange-500' : 'bg-[#0b57d0]']"
        data-testid="cv-frame-make"
        @click="make"
      >{{ confirming ? `确认出 ${count} 张 · 约 ¥${cost.toFixed(2)}` : `${options.length ? "再出" : "出"} ${count} 张 · 约 ¥${cost.toFixed(2)}` }}</button>
      <button v-if="confirming" type="button" class="px-2 py-1.5 rounded-full text-xs text-neutral-600 hover:bg-black/5" @click="confirming = false">取消</button>
    </div>
    <div v-else class="text-[11px] text-neutral-400">这一镜已经通过，要换画面请选中它的视频节点重拍。</div>
  </div>
</template>
