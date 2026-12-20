<script setup lang="ts">
import { ref, watch } from "vue";
import { choiceKey, extractApiError, quoteTakes } from "@/api/webApi";
import type { TakeConfirmation, TakeQuote } from "@/types/web";

const props = defineProps<{
  projectId: string; index: number; action: "regenerate" | "reshoot"; note: string;
  candidates: number; rechain: boolean; submitting: boolean;
}>();
const emit = defineEmits<{
  (e: "cancel"): void;
  (e: "buy", confirmation: TakeConfirmation): void;
}>();

const retry = ref(false);
const quote = ref<TakeQuote>();
const error = ref("");
let requestId = "";
let sequence = 0;

async function load() {
  const token = ++sequence;
  quote.value = undefined;
  error.value = "";
  try {
    const q = await quoteTakes(props.projectId, props.index, {
      action: props.action, note: props.note, candidates: props.candidates, rechain: props.rechain,
      retries_per_take: retry.value ? 1 : 0,
    });
    if (token !== sequence) return;
    requestId = choiceKey();
    quote.value = q;
  } catch (e) {
    if (token === sequence) error.value = extractApiError(e, "报价失败，请重试");
  }
}
watch([retry, () => props.projectId, () => props.candidates, () => props.index, () => props.note, () => props.rechain, () => props.action], load, { immediate: true });
function buy() {
  const q = quote.value;
  if (!q?.affordable || props.submitting) return;
  emit("buy", { request_id: requestId, quote_id: q.quote_id, max_cost_cny: q.total_cny,
    retries_per_take: q.retries_per_take, rechain: props.rechain });
}
const money = (v: number | null) => v == null ? "不限" : "¥" + v.toFixed(2);
</script>

<template>
  <section class="rounded-xl bg-blue-50 p-3 text-xs text-blue-950 space-y-2" data-testid="take-quote" @keydown.esc.stop="emit('cancel')">
    <div class="flex items-center gap-3">
      <strong class="text-sm">镜头 {{ index+1 }} · 重拍 {{ candidates }} 版</strong>
      <button type="button" class="ml-auto underline" :disabled="submitting" @click="emit('cancel')">取消</button>
    </div>
    <p class="break-words">{{ note }}</p>
    <label class="flex gap-2 items-center">
      <input v-model="retry" type="checkbox" :disabled="submitting" />
      检出文字伪影时，每版最多再拍一次，重试会新出首帧
    </label>
    <p v-if="error" role="alert" class="text-red-700">{{ error }} <button type="button" class="underline" @click="load">重新报价</button></p>
    <p v-else-if="!quote" role="status">正在核对预算…</p>
    <template v-else>
      <p>{{ quote.model }} · {{ quote.source === "picked" ? "复用手选 #" + quote.picked : quote.source === "chain" ? "接上一镜 v" + quote.chained_from + " 尾帧" : "独立新首帧" }} · 最多生成 {{ quote.max_video_calls }} 次视频</p>
      <div class="grid grid-cols-2 sm:grid-cols-5 gap-1.5 tabular-nums">
        <span>图片 {{ money(quote.image_cny) }}</span><span>视频 {{ money(quote.video_cny) }}</span>
        <span>评审 {{ money(quote.review_cny) }}</span><span>重试 {{ money(quote.retry_cny) }}</span>
        <span>合成 {{ money(quote.compose_cny) }}</span>
      </div>
      <p class="leading-5">项目已用 {{ money(quote.spent_cny) }} · 已预留 {{ money(quote.reserved_cny) }} · 剩余 {{ money(quote.project_remaining_cny) }} · 工作区本月剩余 {{ money(quote.workspace_remaining_cny) }}</p>
      <p>后续合成约 {{ money(quote.later_compose_cny) }}，本次不收取。未执行的步骤释放预扣。</p>
      <p v-if="!quote.affordable" class="text-rose-700" role="alert">余额不足，请减少版本数或取消重试。</p>
      <button type="button" :disabled="submitting || !quote.affordable" @click="buy" class="px-4 py-2 bg-blue-700 text-white font-medium rounded-full disabled:opacity-40" data-testid="take-buy">确认重拍 {{ candidates }} 版 · 上限 {{ money(quote.total_cny) }}</button>
    </template>
  </section>
</template>
