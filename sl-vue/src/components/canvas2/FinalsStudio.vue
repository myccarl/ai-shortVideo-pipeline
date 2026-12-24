<script setup lang="ts">
import { tx, txServer } from "@/i18n";
// 「出正片」：样片都看过了，挑哪几镜出高清正片；报价由后端按勾选重算，确认后一次做完并重新合成
import axios from "axios";
import { computed, onMounted, ref } from "vue";
import { extractApiError, fetchFinalPlan, makeFinals } from "@/api/webApi";
import { pauseOnLeave, playOnHover, type StudioShot } from "@/components/studio/studioTypes";
import { useWebProjectStore } from "@/stores/webProjectStore";
import type { FinalPlan, FinalSkipReason } from "@/types/web";

const props = defineProps<{
  projectId: string;
  shots: StudioShot[];
  vertical: boolean;
  /** 从某个镜头点进来：先只勾这一镜 */
  only?: number;
}>();
const emit = defineEmits<{ (e: "close"): void }>();
const store = useWebProjectStore();

const plan = ref<FinalPlan | null>(null);
const picked = ref<number[]>([]);
const loading = ref(false);
const warning = ref("");
let request = 0;

const SKIPPED: Record<FinalSkipReason, string> = {
  made: tx("已经出过正片，切换到那一版就行"),
  expired: tx("样片过期了，要出正片得先重拍一版样片"),
  changed: tx("有改动还没拍进去，先更新这一镜"),
  unavailable: tx("这一版不能出正片，请重拍一版样片"),
};
const shotOf = (index: number) => props.shots.find((s) => s.index === index);
const clipUrl = (index: number, n: number) => shotOf(index)?.versions.find((v) => v.n === n)?.url ?? "";
const recompose = computed(() => plan.value?.items.find((i) => i.kind === "recompose")?.cost_cny ?? 0);

async function load(shots?: number[]): Promise<void> {
  const seq = ++request;
  loading.value = true;
  try {
    const next = await fetchFinalPlan(props.projectId, shots);
    if (seq !== request) return;
    plan.value = next;
    picked.value = next.shots.filter((s) => s.selected).map((s) => s.index);
  } catch (err) {
    if (seq === request) warning.value = extractApiError(err, tx("暂时没能获取价格，请重试"));
  } finally {
    if (seq === request) loading.value = false;
  }
}
onMounted(() => load(props.only == null ? undefined : [props.only]));

function toggle(index: number): void {
  if (store.submitting) return;
  warning.value = "";
  picked.value = picked.value.includes(index) ? picked.value.filter((i) => i !== index) : [...picked.value, index].sort((a, b) => a - b);
  void load(picked.value);
}

async function confirm(): Promise<void> {
  if (!plan.value || !picked.value.length || loading.value || store.submitting) return;
  store.submitting = true;
  store.clearFeedback();
  try {
    await makeFinals(props.projectId, plan.value.plan_id, picked.value);
    if (store.currentProject?.id === props.projectId) {
      store.currentProject.status = "generating";
      store.progressMessage = tx("正在出正片…");
    }
    emit("close");
  } catch (err) {
    warning.value = extractApiError(err, tx("没能开始，请稍后重试"));
    if (axios.isAxiosError(err) && err.response?.status === 409) {
      warning.value = tx("情况有变化，请重新确认价格");
      await load(picked.value);
    }
  } finally {
    store.submitting = false;
  }
}
</script>

<template>
  <section class="satin-navy absolute inset-0 z-30 flex flex-col text-slate-200" role="dialog" :aria-label="tx('出正片')" data-testid="cv-finals">
    <header class="flex shrink-0 items-baseline gap-4 px-5 pb-3 pt-5 md:px-10 md:pt-7">
      <h2 class="shrink-0 font-serif text-3xl tracking-wide text-white">{{ tx("出正片") }}</h2>
      <p class="hidden text-[13px] text-slate-300 sm:block">{{ tx("样片看过了，把满意的镜头做成 1080p。构图、动作和时长沿用样片，细节可能略有不同。") }}</p>
      <button type="button" class="ml-auto h-8 w-8 self-center rounded-full text-white hover:bg-white/10" :aria-label="tx('关闭（Esc）')" @click="emit('close')">✕</button>
    </header>

    <div class="min-h-0 flex-1 overflow-y-auto px-5 pb-6 pt-3 md:px-10">
      <div v-if="plan" class="flex flex-wrap gap-x-6 gap-y-8">
        <button
          v-for="(s, i) in plan.shots" :key="s.index" type="button" :aria-pressed="picked.includes(s.index)" :data-testid="`cv-final-${s.index}`"
          :class="['cv-node text-left', vertical ? 'w-[132px] md:w-[200px]' : 'w-[230px]']" :style="{ animationDelay: `${i * 60}ms` }" @click="toggle(s.index)"
        >
          <span
            :class="['relative block overflow-hidden border bg-neutral-950 transition duration-500', vertical ? 'aspect-[9/16]' : 'aspect-video',
              picked.includes(s.index) ? 'border-gold-300 outline outline-1 outline-offset-4 outline-gold-500' : 'border-white/20 opacity-50 hover:opacity-80']"
          >
            <video :src="clipUrl(s.index, s.version)" class="h-full w-full object-cover" muted loop playsinline preload="metadata" @mouseenter="playOnHover" @mouseleave="pauseOnLeave" />
            <span v-if="picked.includes(s.index)" class="absolute right-2 top-2 flex h-6 w-6 items-center justify-center rounded-full bg-gold-300 text-[13px] text-neutral-950" aria-hidden="true">✓</span>
          </span>
          <span class="mt-3 flex items-baseline justify-between">
            <span class="font-serif text-[17px] text-white">{{ tx("镜头 {0}", [shotOf(s.index)?.no ?? s.index + 1]) }}</span>
            <span class="text-[13px] tabular-nums text-gold-200">¥{{ s.cost_cny.toFixed(2) }}</span>
          </span>
        </button>
      </div>
      <p v-if="plan && !plan.shots.length" class="py-10 text-center font-serif text-xl text-white">{{ tx("现在没有可以出正片的样片") }}</p>
      <p v-if="!plan && loading" class="text-[13px]" role="status">{{ tx("正在核对价格…") }}</p>
      <ul v-if="plan?.skipped.length" class="mt-8 space-y-1.5 border-t border-white/15 pt-4 text-[13px] text-slate-300" data-testid="cv-finals-skipped">
        <li v-for="s in plan.skipped" :key="s.index"><span class="mr-2 text-white">{{ tx("镜头 {0}", [shotOf(s.index)?.no ?? s.index + 1]) }}</span>{{ SKIPPED[s.reason] }}</li>
      </ul>
    </div>

    <footer class="shrink-0 border-t border-gold-500/60 px-5 py-4 md:px-10">
      <p v-if="warning" role="alert" class="mb-3 text-[13px] text-rose-200">{{ txServer(warning) }}</p>
      <div class="flex flex-wrap items-center gap-x-6 gap-y-3 text-[13px]">
        <p v-if="picked.length" class="min-w-0 flex-1 basis-60 leading-5 text-slate-300">
          {{ tx("做好后自动换上并重新合成（约 ¥{0}）。样片会保留，随时能换回去。", [recompose.toFixed(2)]) }}
        </p>
        <button v-if="!plan && !loading" type="button" class="underline underline-offset-4" @click="load()">{{ tx("重新获取价格") }}</button>
        <button
          type="button" class="sheen ml-auto bg-gold-300 px-6 py-2.5 text-neutral-950 disabled:opacity-40" data-testid="cv-finals-confirm"
          :disabled="!plan || !picked.length || loading || store.submitting" @click="confirm"
        >{{ picked.length ? tx("出 {0} 镜正片 · 约 ¥{1}", [picked.length, (plan?.total_cny ?? 0).toFixed(2)]) : tx("先选镜头") }}</button>
      </div>
    </footer>
  </section>
</template>
