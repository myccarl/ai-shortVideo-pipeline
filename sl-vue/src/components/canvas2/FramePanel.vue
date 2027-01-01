<script setup lang="ts">
import { tx, txServer } from "@/i18n";
// 画布底部面板（选中首帧节点时）：先出几张首帧并排挑，挑好再拍视频。
// 图比视频便宜得多：先把画面挑对，是最省钱的画质提升。
import { computed, ref, watch } from "vue";
import ApprovalNotice from "./ApprovalNotice.vue";
import { buildAuthorizedAssetUrl } from "@/api/webApi";
import type { StudioShot } from "@/components/studio/studioTypes";
import type { WebFrameOption } from "@/types/web";

const props = defineProps<{
  shot: StudioShot;
  submitting: boolean;
  /** 这一镜是不是排在后面、可能接上一镜结尾拍：挑了图就不接了 */
  afterFirst: boolean;
  /** 图片模型能不能用几张图合成一张 */
  canCompose?: boolean;
}>();

const emit = defineEmits<{
  (e: "make", n: number, note: string, blind?: boolean, extra?: number): void;
  (e: "veto", value: boolean): void;
  (e: "present", index: number, stage: "frame", order: number[]): void;
  (e: "pick", n: number): void;
  (e: "edit", n: number): void;
  (e: "compose"): void;
  /** 已通过的镜头挑好首帧后，去视频节点重拍 */
  (e: "shoot"): void;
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
/** 已通过的镜头也能换首帧，下次重拍时用 */
const choosable = computed(() => pickable.value || !!props.shot.raw.reshootable);
const optionLabel = (o: WebFrameOption): string =>
  o.origin?.type === "edit" ? tx("由 #{0} 改成", [o.origin.from]) : o.origin?.type === "compose" ? tx("由 {0} 张图合成", [o.origin.refs.length]) : o.origin?.type === "grab" ? tx("视频截帧") : o.candidate_id ? tx("评审已关闭") : tx("旧版候选");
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
    class="cv-panel w-full max-w-[760px] max-h-[70vh] overflow-y-auto p-3.5 space-y-2.5"
    data-testid="cv-frame-panel"
    @keydown.stop
  >
    <div class="flex flex-wrap items-center gap-2 text-xs text-neutral-500">
      <span class="font-serif text-xl text-neutral-900">{{ tx("镜头 {0} · 首帧", [shot.no]) }}</span>
      <span v-if="shot.raw.frame_pick_stale" class="text-rose-700">{{ tx("#{0} 已失效", [picked]) }}</span>
      <span v-else-if="picked">{{ tx("用第 {0} 张拍", [picked]) }}</span>
      <span v-else>{{ tx("自动出图") }}</span>
      <button v-if="picked && (pickable || shot.raw.frame_pick_next)" type="button" class="text-blue-700" :disabled="submitting" @click="emit('pick', 0)">{{ tx("取消选择") }}</button>
      <button v-if="canCompose" type="button" class="ml-auto border border-gold-500 px-3 py-1 text-neutral-900 hover:bg-gold-100 disabled:opacity-40" :disabled="submitting" data-testid="cv-frame-compose" @click="emit('compose')">{{ tx("多图合成") }}</button>
      <button type="button" :class="[canCompose ? '' : 'ml-auto', 'w-6 h-6 rounded-full hover:bg-neutral-100']" :title="tx('关闭')" @click="emit('close')">✕</button>
    </div>

    <p class="text-[12px] text-neutral-500 leading-relaxed">
      {{ tx("出图约 ¥{0} / 张", [unit.toFixed(2)]) }}<span v-if="reviewUnit">{{ tx("，评审另计约 ¥{0} / 张", [reviewUnit.toFixed(2)]) }}</span>{{ tx("。") }}
      <template v-if="afterFirst">{{ tx("挑了图，这一镜就不接上一镜的结尾画面，衔接处改为转场。") }}</template>
    </p>

    <ApprovalNotice stage="frame" :policy="shot.raw.approval?.frame" @veto="emit('veto', $event)" />
    <label v-if="allowExtra && pickable" class="block text-xs">
      <input type="checkbox" v-model="extra" /> {{ tx("低分时最多再出一轮，额外上限 ¥{0}，两轮共计最多 ¥{1}", [cost.toFixed(2), (2*cost).toFixed(2)]) }}
    </label>
    <div aria-live="polite" class="text-xs space-y-1">
      <p v-if="batch?.status === 'generating'">{{ tx("正在生成首帧…") }}</p>
      <p v-if="batch?.status === 'scoring'" role="status">{{ tx("首帧评分中，结果仅供参考…") }}</p>
      <p v-if="batch?.status === 'failed'" class="text-rose-700">
        {{ batch.spec_error ? txServer(batch.spec_error) : tx("本批生成失败，请检查参考图或稍后重试。") }}
      </p>
      <p v-if="batch?.failed?.length" class="text-rose-700">{{ tx("未生成图片 · #{0}，编号保留", [batch.failed.join(tx("、#"))]) }}</p>
      <p v-if="shot.raw.frame_inputs_stale" class="text-amber-700">{{ tx("参考图已变化，请先在画布上点开对应的商品或素材同步。历史图片仍可查看。") }}</p>
      <p v-if="pickable && shot.raw.frame_suggestion === 2" class="text-blue-700">{{ tx("试点建议选 2 张作对比，可自行调整。") }}</p>
      <label v-if="pickable && !options.length && shot.raw.selection_tracking && rank" class="flex gap-2 items-center text-neutral-700">
        <input v-model="blind" type="checkbox" data-testid="cv-blind" />
        {{ tx("本镜盲选 · 按编号展示，隐藏推荐和分数。首次出图后固定。") }}
      </label>
      <p v-if="shot.raw.frame_blind" class="text-blush-700 font-medium">{{ tx("盲选中 · 请根据画面自行判断，分数和推荐已隐藏") }}</p>
      <div v-if="modern && rank && !shot.raw.frame_blind" class="flex flex-wrap gap-2 items-center rounded-lg px-2.5 py-2 bg-emerald-100 text-emerald-700">
        <strong v-if="bestN">{{ tx("推荐 #{0} · 合格候选中综合分最高", [bestN]) }}</strong>
        <strong v-else-if="rank.tied.length">{{ tx("#{0} 并列，请手动选择", [rank.tied.join(tx("、#"))]) }}</strong>
        <strong v-else>{{ tx("暂无可推荐图片，请人工确认") }}</strong>
        <span v-if="rank.order.length">{{ tx("合格顺序 #{0}", [rank.order.join(" › #")]) }}</span>
        <button v-if="rank.order.length || fixedOrder" class="ml-auto underline underline-offset-2" type="button" data-testid="cv-frame-sort" @click="toggleOrder">{{ fixedOrder ? tx("恢复编号") : tx("按推荐排序") }}</button>
      </div>
    </div>

    <div v-if="options.length" class="grid grid-cols-2 sm:grid-cols-4 gap-2" data-testid="cv-frame-options">
      <div v-for="o in displayed" :key="o.candidate_id || o.n" class="relative flex min-w-0">
      <button
        v-if="shot.raw.frame_editable" type="button" :disabled="submitting" :data-testid="`cv-frame-edit-${o.n}`"
        class="absolute left-1.5 top-7 z-10 bg-white/90 px-2 py-0.5 text-[11px] text-neutral-900 hover:bg-gold-200 disabled:opacity-40" @click="emit('edit', o.n)"
      >{{ tx("改图") }}</button>
      <button
        type="button"
        :disabled="submitting || !choosable || o.stale"
        :aria-pressed="o.n === picked"
        :class="[
          'relative w-full min-w-0 flex flex-col rounded-xl overflow-hidden border-2 bg-neutral-50 text-left disabled:cursor-default focus-visible:outline-blue-600',
          o.n === picked ? 'border-blue-600 ring-2 ring-blue-600/20' : 'border-transparent hover:border-black/20',
        ]"
        :title="o.note ? tx('补充：{0}', [o.note]) : ''"
        :data-testid="`cv-frame-option-${o.n}`"
        @click="emit('pick', o.n === picked ? 0 : o.n)"
      >
        <img :src="buildAuthorizedAssetUrl(o.url)" :alt="tx('首帧 #') + o.n" class="w-full aspect-square object-contain block bg-neutral-100" draggable="false" />
        <span class="absolute left-1 top-1 px-1.5 rounded-sm film bg-black/55 text-white text-[10px]">#{{ o.n }}</span>
        <span v-if="o.n === picked" class="absolute right-1 top-1 px-1.5 rounded-sm bg-neutral-900 text-white text-[10px]">{{ tx("已挑") }}</span>
        <span v-else-if="o.n === bestN" class="absolute right-1 top-1 px-1.5 rounded-sm bg-emerald-700 text-white text-[10px]">{{ modern ? tx("推荐") : tx("旧版推荐") }}</span>
        <span class="w-full px-2 py-1.5 text-[11px] leading-relaxed text-neutral-700 break-words">
          <strong v-if="o.stale" class="block text-amber-700">{{ tx("历史图片 · 输入已过期") }}</strong>
          <span v-if="shot.raw.frame_blind">{{ tx("盲选候选 #{0}", [o.n]) }}</span>
          <template v-else-if="o.evaluation">
            <strong v-if="o.evaluation.status === 'manual'" class="block text-amber-700">{{ tx("待人工确认") }}</strong>
            <strong v-else-if="o.evaluation.status === 'blocked'" class="block text-rose-700">{{ tx("不推荐") }}</strong>
            <strong v-if="o.evaluation.total != null" class="block text-neutral-900">{{ tx("综合 {0} / 100", [o.evaluation.total]) }}</strong>
            <span v-for="p in o.evaluation.products" :key="p.id" class="block">{{ p.title }} · {{ p.score ?? tx("未核实") }}</span>
            <span class="block">{{ tx("图文 {0} · 质量 {1}", [o.evaluation.match ?? "—", o.evaluation.quality ?? "—"]) }}</span>
            <span v-if="o.evaluation.character != null" class="block">{{ tx("人物 {0}", [o.evaluation.character]) }}</span>
            <span :class="o.evaluation.status === 'blocked' ? 'text-rose-700' : ''">{{ o.evaluation.reasons.map(txServer).join(tx("，")) }}</span>
            <span v-if="o.evaluation.model === 'fixture'" class="block text-neutral-500">{{ tx("模拟评审") }}</span>
            <span v-if="o.evaluation.source === 'cache'" class="block">{{ tx("复用评审 · ¥0") }}</span>
          </template>
          <span v-else>{{ optionLabel(o) }}{{ o.artifact ? tx(" · 疑似有字") : "" }}</span>
          <span v-if="o.note" class="block">{{ tx("补充要求 · {0}", [o.note]) }}</span>
        </span>
      </button>
      </div>
    </div>
    <details v-if="modern && rank && !shot.raw.frame_blind" class="text-[11px] text-neutral-700">
      <summary class="cursor-pointer">{{ tx("评分规则和评审费用") }}</summary>
      <p>{{ tx("逐件核对商品，全部达标后按商品还原 50%、图文 30%、质量 20% 排序。无商品时按图文 60%、质量 40% 排序。") }}</p>
      <p v-for="o in options.filter(o => o.evaluation)" :key="o.n">
        {{ tx("#{0} · {1} / {2} · {3} ms · 估算 ¥{4} · {5}", [o.n, o.evaluation?.model, o.evaluation?.rule_version, o.evaluation?.elapsed_ms, o.evaluation?.estimated_cny, o.evaluation?.actual_cny == null ? tx("暂无可核实账单") : tx("本次评审 ¥") + o.evaluation.actual_cny]) }}
      </p>
    </details>
    <div v-if="options.length && pickable" class="text-[11px] text-neutral-500">
      {{ tx("点一张就用它拍。再点一次取消，回到自动出图。挑选不花钱。") }}
    </div>

    <div v-if="pickable" class="flex flex-wrap items-center gap-2">
      <input
        v-model="note"
        type="text"
        maxlength="300"
        :placeholder="tx('补充画面要求（可不填），比如：暖色、近景、商品放正中')"
        class="flex-1 min-w-[200px] rounded-sm border border-neutral-200 px-3 py-1.5 text-xs outline-none focus:border-blue-600"
        data-testid="cv-frame-note"
      />
      <div class="flex items-center rounded-sm bg-neutral-100 p-0.5 text-xs">
        <button
          v-for="c in COUNTS"
          :key="c"
          type="button"
          :class="['px-2.5 py-1 rounded-sm', c === count ? 'bg-white shadow-sm text-neutral-900' : 'text-neutral-500']"
          @click="count = c; confirming = false"
        >{{ tx("{0} 张", [c]) }}</button>
      </div>
      <button
        type="button"
        :disabled="submitting || shot.raw.frame_inputs_stale"
        :class="['px-3 py-1.5 rounded-sm text-xs text-white disabled:opacity-40', confirming ? 'bg-rose-600' : 'bg-neutral-900']"
        data-testid="cv-frame-make"
        @click="make"
      >{{ confirming ? tx("确认出 {0} 张 · 约 ¥{1}", [count, cost.toFixed(2)]) : tx("{0} {1} 张 · 约 ¥{2}", [options.length ? tx("再出") : tx("出"), count, cost.toFixed(2)]) }}</button>
      <button v-if="confirming" type="button" class="px-2 py-1.5 rounded-sm text-xs text-neutral-700 hover:bg-neutral-100" @click="confirming = false">{{ tx("取消") }}</button>
    </div>
    <div v-else class="flex flex-wrap items-center gap-3 text-xs text-neutral-500">
      <span class="flex-1">{{ choosable ? tx("这一镜已经通过。点一张图，下次重拍就从它开始，挑选不花钱。") : tx("这一镜已经通过，要换画面请选中它的视频节点重拍。") }}</span>
      <button v-if="shot.raw.frame_pick_next" type="button" class="bg-neutral-900 px-4 py-2 text-white" data-testid="cv-frame-shoot" @click="emit('shoot')">{{ tx("去重拍") }}</button>
    </div>
  </div>
</template>
