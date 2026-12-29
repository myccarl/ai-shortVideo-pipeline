<script setup lang="ts">
import { locale, tx, txServer } from "@/i18n";
import { computed, ref, watch } from "vue";
import { choiceKey, extractApiError, quoteTakes } from "@/api/webApi";
import type { ShotApproval, TakeConfirmation, TakeQuote } from "@/types/web";

const props = defineProps<{
  policy?: ShotApproval; projectId: string; index: number; action: "regenerate" | "reshoot"; note: string;
  candidates: number; rechain: boolean; submitting: boolean;
  /** 这个模型能先拍样片 */
  drafts?: boolean;
}>();
const emit = defineEmits<{
  (e: "cancel"): void;
  (e: "buy", confirmation: TakeConfirmation): void;
}>();

const retry = ref(false);
const blind = ref(false);
const extra = ref(false);
/** null = 按镜头原来的设置 */
const draft = ref<boolean | null>(null);
const isDraft = ref(false);
const quote = ref<TakeQuote>();
const error = ref("");
const allowExtra = computed(() => {
  const p = props.policy;
  return p?.mode === "auto" && !p.veto && !blind.value && !retry.value &&
    props.candidates >= 2 && quote.value && p.extra >= quote.value.total_cny;
});
let requestId = "";
let sequence = 0;

async function load() {
  const token = ++sequence;
  quote.value = undefined;
  extra.value = false;
  error.value = "";
  try {
    const q = await quoteTakes(props.projectId, props.index, {
      action: props.action, note: props.note, candidates: props.candidates, rechain: props.rechain,
      retries_per_take: retry.value ? 1 : 0, blind: blind.value,
      ...(draft.value === null ? {} : { draft: draft.value }),
    });
    if (token !== sequence) return;
    requestId = choiceKey();
    quote.value = q;
    isDraft.value = q.quality === "draft";
  } catch (e) {
    if (token === sequence) error.value = extractApiError(e, tx("报价失败，请重试"));
  }
}
watch([retry, blind, draft, () => props.projectId, () => props.candidates, () => props.index, () => props.note, () => props.rechain, () => props.action], load, { immediate: true });
function buy() {
  const q = quote.value;
  if (!q?.affordable || props.submitting) return;
  emit("buy", { ...(blind.value ? { blind: true } : {}), ...(draft.value === null ? {} : { draft: draft.value }),
    ...(extraRound.value ? { extra_max_cny: q.total_cny } : {}),
    request_id: requestId, quote_id: q.quote_id, max_cost_cny: q.total_cny,
    retries_per_take: q.retries_per_take, rechain: props.rechain });
}
function money(value: number | null): string {
  if (value == null) return tx("不限");
  const amount = value.toFixed(2);
  return "¥" + (locale === "ru" ? amount.replace(".", ",") : amount);
}

const extraRound = computed(() => extra.value && allowExtra.value);
const rounds = computed(() => extraRound.value ? 2 : 1);
const maximum = computed(() => money((quote.value?.total_cny ?? 0) * rounds.value));
const costRows = computed(() => {
  const q = quote.value;
  if (!q) return [];
  const rows = [
    [tx("生成图片费用"), money(q.image_cny)],
    [tx("生成视频"), money(q.video_cny)],
    [tx("质量检查"), money(q.review_cny)],
    [tx("重试费用"), money(q.retry_cny)],
    [tx("合成视频费用"), money(q.compose_cny)],
  ];
  if (extraRound.value) rows.push([tx("额外一轮"), money(q.total_cny)]);
  return rows;
});
const budgetRows = computed(() => {
  const q = quote.value;
  if (!q) return [];
  return [
    [tx("项目已用"), money(q.spent_cny)],
    [tx("已预留"), money(q.reserved_cny)],
    [q.project_remaining_cny == null ? tx("项目预算") : tx("项目剩余"), money(q.project_remaining_cny)],
    [q.workspace_remaining_cny == null ? tx("工作区月度预算") : tx("工作区本月剩余"), money(q.workspace_remaining_cny)],
  ];
});

function describeSource(q: TakeQuote): string {
  if (q.source === "picked") return tx("复用手选 #") + q.picked;
  if (q.source === "chain") {
    if (locale === "ru") return tx("接上一镜 v{0} 尾帧", [q.chained_from]);
    return tx("接上一镜 v") + q.chained_from + tx(" 尾帧");
  }
  return tx("独立新首帧");
}
</script>

<template>
  <section class="rounded-xl bg-blue-50 p-3 text-xs text-blue-700 space-y-2" data-testid="take-quote" @keydown.esc.stop="emit('cancel')">
    <div class="flex items-center gap-3">
      <strong class="text-sm">{{ tx("镜头 {0} · 重拍 {1} 版", [index+1, candidates]) }}</strong>
      <button type="button" class="ml-auto underline" :disabled="submitting" @click="emit('cancel')">{{ tx("取消") }}</button>
    </div>
    <p class="break-words">{{ txServer(note) }}</p>
    <label v-if="drafts" class="flex gap-2 items-center">
      <input type="checkbox" :checked="isDraft" :disabled="submitting" data-testid="take-draft" @change="draft = isDraft = ($event.target as HTMLInputElement).checked" />
      {{ tx("先拍样片（480p，便宜），满意后再出 1080p 正片") }}
    </label>
    <label class="flex gap-2 items-center">
      <input v-model="retry" type="checkbox" :disabled="submitting" />
      {{ tx("检出文字伪影时，每版最多再拍一次，重试会新出首帧") }}
    </label>
    <label v-if="candidates > 1" class="flex gap-2 items-center">
      <input v-model="blind" type="checkbox" :disabled="submitting" /> {{ tx("本批盲选 · 隐藏分数和推荐，由你选择") }}
    </label>
    <p v-if="error" role="alert" class="text-red-700">{{ error }} <button type="button" class="underline" @click="load">{{ tx("重新报价") }}</button></p>
    <p v-else-if="!quote" role="status">{{ tx("正在核对预算…") }}</p>
    <template v-else>
      <p>{{ tx("{0} · {1} · 最多生成 {2} 次视频", [quote.model, describeSource(quote), quote.max_video_calls * (locale === "ru" ? rounds : 1)]) }}</p>
      <div v-if="locale === 'ru'" class="grid grid-cols-[repeat(auto-fit,minmax(min(100%,16rem),1fr))] gap-3 tabular-nums">
        <table class="w-full text-left leading-5">
          <thead class="border-b border-blue-200">
            <tr>
              <th scope="col" class="font-medium">{{ tx("费用明细") }}</th>
              <th scope="col" class="text-right font-medium">{{ tx("费用") }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="[label, amount] in costRows" :key="label">
              <th scope="row" class="font-normal">{{ label }}</th>
              <td class="text-right">{{ amount }}</td>
            </tr>
          </tbody>
          <tfoot class="border-t border-blue-200 text-blue-900">
            <tr>
              <th scope="row" class="pt-1">{{ tx("最高费用") }}</th>
              <td class="pt-1 text-right font-bold" aria-live="polite">{{ maximum }}</td>
            </tr>
          </tfoot>
        </table>
        <dl class="space-y-2 rounded-lg bg-blue-100 p-3">
          <div v-for="[label, amount] in budgetRows" :key="label" class="flex items-baseline justify-between gap-2">
            <dt>{{ label }}</dt>
            <dd class="shrink-0 font-medium text-blue-900">{{ amount }}</dd>
          </div>
        </dl>
      </div>
      <div v-else class="grid grid-cols-2 sm:grid-cols-5 gap-1.5 tabular-nums">
        <span>{{ tx("图片 {0}", [money(quote.image_cny)]) }}</span><span>{{ tx("视频 {0}", [money(quote.video_cny)]) }}</span>
        <span>{{ tx("评审 {0}", [money(quote.review_cny)]) }}</span><span>{{ tx("重试 {0}", [money(quote.retry_cny)]) }}</span>
        <span>{{ tx("合成 {0}", [money(quote.compose_cny)]) }}</span>
      </div>
      <p v-if="locale !== 'ru'" class="leading-5">{{ tx("项目已用 {0} · 已预留 {1} · 剩余 {2} · 工作区本月剩余 {3}", [money(quote.spent_cny), money(quote.reserved_cny), money(quote.project_remaining_cny), money(quote.workspace_remaining_cny)]) }}</p>
      <p>{{ tx("后续合成约 {0}，本次不收取。未执行的步骤释放预扣。", [money(quote.later_compose_cny)]) }}</p>
      <p v-if="!quote.affordable" class="text-rose-700" role="alert">{{ tx("余额不足，请减少版本数或取消重试。") }}</p>
      <label v-if="allowExtra" class="flex gap-2 items-center">
        <input v-model="extra" type="checkbox" :disabled="submitting" />
        {{ tx("低分时最多再拍一轮，另计上限 {0}，两轮最多 {1} 次视频", [money(quote.total_cny), candidates * 2]) }}
      </label>
      <button type="button" :disabled="submitting || !quote.affordable" @click="buy" class="px-4 py-2 bg-blue-700 text-white font-medium rounded-sm disabled:opacity-40" data-testid="take-buy">
        {{ locale === "ru" ? tx("确认重拍 · 上限 {0}", [maximum]) : tx("确认重拍 {0} 版 · 上限 {1}", [candidates, maximum]) }}
      </button>
    </template>
  </section>
</template>
