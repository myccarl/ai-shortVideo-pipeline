<script setup lang="ts">
import { tx, txServer } from "@/i18n";
import axios from "axios";
import { ref, watch } from "vue";
import { extractApiError, fetchRefreshPlan, refreshProject } from "@/api/webApi";
import { DEMO_MODE } from "@/demo/mode";
import { useWebProjectStore } from "@/stores/webProjectStore";
import type { RefreshPlan, RefreshReason, WebProjectDetail } from "@/types/web";

const props = defineProps<{ project: WebProjectDetail }>();
const store = useWebProjectStore();
const plan = ref<RefreshPlan | null>(null);
const open = ref(false);
const loading = ref(false);
const warning = ref("");
const labels: Record<RefreshReason, string> = {
  chain: tx("接不上上一镜"),
  subject: tx("用的是旧商品图"),
  material: tx("场景或道具有更新"),
  character: tx("用的是旧定妆照"),
  script: tx("画面描述改了"),
  final: tx("成片要重新合成"),
  voice: tx("旁白改了，重新配音"),
  captions: tx("字幕更新"),
};
let request = 0;

async function quote() {
  if (DEMO_MODE) return;
  const seq = ++request;
  loading.value = true;
  try {
    const next = await fetchRefreshPlan(props.project.id);
    if (seq !== request) return;
    if (open.value && plan.value?.plan_id !== next.plan_id) warning.value = tx("情况有变化，请重新确认价格");
    plan.value = next;
    if (!next.items.length && open.value) {
      open.value = false;
      store.notice = tx("当前已是最新，无需更新");
    }
  } catch (err) {
    if (seq !== request) return;
    plan.value = null;
    open.value = false;
    store.error = extractApiError(err, tx("暂时没能获取价格，请重试"));
  } finally {
    if (seq === request) loading.value = false;
  }
}

watch(() => props.project, quote, { immediate: true });

async function confirm() {
  if (store.submitting || loading.value || !plan.value?.items.length) return;
  const id = props.project.id;
  store.submitting = true;
  store.clearFeedback();
  try {
    await refreshProject(id, plan.value.plan_id);
    open.value = false;
    if (store.currentProject?.id === id) {
      store.currentProject.status = "generating";
      store.progressMessage = tx("正在更新镜头和成片…");
    }
  } catch (err) {
    if (axios.isAxiosError(err) && err.response?.status === 409) {
      warning.value = tx("情况有变化，请重新确认价格");
      await quote();
    } else {
      warning.value = extractApiError(err, tx("更新失败，请稍后重试"));
    }
  } finally {
    store.submitting = false;
  }
}
</script>

<template>
  <div v-if="plan?.items.length" class="relative" @keydown.esc="open = false">
    <button type="button" class="rounded-sm bg-amber-500 px-4 py-1.5 font-medium text-neutral-900 disabled:opacity-50"
            :disabled="store.submitting" :aria-expanded="open" data-testid="cv-refresh"
            @click="open = !open; warning = ''">
      {{ tx("更新过期的 {0} 项", [plan.items.length]) }}
    </button>
    <template v-if="open">
      <div class="fixed inset-0 z-30" @click="open = false" />
      <section role="dialog" :aria-label="tx('更新清单')" class="absolute right-0 top-full z-40 mt-2 w-[360px] max-w-[90vw] rounded-2xl border border-neutral-200 bg-white p-4 text-neutral-900 shadow-xl">
        <h2 class="font-serif text-sm ">{{ tx("更新清单") }}</h2>
        <p v-if="plan.items.some(i => i.kind === 'reshoot')" class="mt-1 leading-5 text-neutral-500">{{ tx("重拍后自动选用新版，再合成成片。原版本会保留。") }}</p>
        <ul class="my-2 max-h-[45vh] divide-y divide-neutral-100 overflow-auto">
          <li v-for="item in plan.items" :key="item.index ?? 'final'" class="flex items-center justify-between gap-3 py-3">
            <div>
              <strong v-if="item.kind === 'reshoot'" class="mr-2">{{ tx("镜头 {0}", [(item.index ?? 0) + 1]) }}</strong>
              <span>{{ item.reasons.map(r => labels[r]).join(tx("、")) }}</span>
              <p v-if="item.kind === 'recompose' && item.reasons.join() === 'final' && project.final_stale_reasons?.length && plan.items.length === 1"
                 class="mt-1 text-neutral-500">{{ project.final_stale_reasons.map(txServer).join(tx("、")) }}</p>
            </div>
            <span class="tabular-nums">¥{{ item.cost_cny.toFixed(2) }}</span>
          </li>
        </ul>
        <div class="flex justify-between border-t border-neutral-200 pt-3 text-sm font-semibold">
          <span>{{ tx("合计") }}</span><span class="tabular-nums">{{ tx("约 ¥{0}", [plan.total_cny.toFixed(2)]) }}</span>
        </div>
        <p v-if="warning" role="alert" class="mt-3 text-amber-700">{{ txServer(warning) }}</p>
        <div class="mt-4 flex justify-end gap-3">
          <button type="button" class="rounded-sm px-3 py-2 hover:bg-neutral-100" @click="open = false">{{ tx("取消") }}</button>
          <button type="button" class="rounded-sm bg-neutral-900 px-4 py-2 text-white disabled:opacity-50"
                  data-testid="cv-refresh-confirm" :disabled="loading || store.submitting" @click="confirm">
            {{ tx("确认更新 · 约 ¥{0}", [plan.total_cny.toFixed(2)]) }}
          </button>
        </div>
      </section>
    </template>
  </div>
  <template v-else-if="!loading">
    <button v-if="!plan && !DEMO_MODE" type="button" class="text-blue-700" @click="quote">{{ tx("重新获取价格") }}</button>
    <slot />
  </template>
</template>
