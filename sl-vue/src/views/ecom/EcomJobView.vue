<script setup lang="ts">
import { tx, txServer } from "@/i18n";
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { buildAuthorizedAssetUrl, extractApiError } from "@/api/webApi";
import { queueLabel } from "@/types/web";
import {
  applyJobBrand,
  approveEcomPlan,
  continueEcomJob,
  decideEcomShot,
  rewriteEcomLines, ecomReviewFileUrl,
  fetchEcomJob,
  fetchEcomOptions,
  listBrandKits,
  resumeEcomJob,
  saveJobAsProduct,
  setJobOfferCard,
  uploadEcomFootage,
} from "@/api/ecomApi";
import { getActivePinia } from "pinia";
import { useAuthStore } from "@/stores/auth";
import { DESKTOP_MODE } from "@/desktop/mode";
import EcomCanvas from "@/components/commercial/EcomCanvas.vue";
import GuidedQuote from "@/components/ecom/GuidedQuote.vue";
import GuidedReview from "@/components/ecom/GuidedReview.vue";
import GuidedShoot from "@/components/ecom/GuidedShoot.vue";
import GuidedSteps from "@/components/ecom/GuidedSteps.vue";
import OfferCardForm from "@/components/ecom/OfferCardForm.vue";
import {
  SHOT_ROLE_LABELS,
  ecomStatusClass,
  editableCard,
  isCardReady,
  isEcomJobActive,
  type BrandKit,
  type EcomJobDetail,
  type OfferCard,
} from "@/types/ecom";

const props = defineProps<{ id: string }>();
const router = useRouter();
const auth = getActivePinia() ? useAuthStore() : undefined;
const job = ref<EcomJobDetail | null>(null);
const error = ref("");
const resuming = ref(false);
const brandKits = ref<BrandKit[]>([]);
const brandChoice = ref("");
const busy = ref("");
const notice = ref("");
const savedProductId = ref("");
let timer: ReturnType<typeof setTimeout> | null = null;

const active = computed(() => (job.value ? isEcomJobActive(job.value.status) : false));
const canResume = computed(() => job.value?.job_id === props.id && job.value.resumable && !job.value.voice_pending);
const rendering = computed(() => !DESKTOP_MODE && job.value?.status === "done" && job.value.offer_card?.status === "rendering");
const cardOpen = ref(false);
const card = ref(editableCard());
const cardBlocked = ref("");
const spec = (key: string) => String(job.value?.spec?.[key] ?? "");

async function openCard(): Promise<void> {
  card.value = editableCard(
    job.value?.offer_card?.spec ?? { price: spec("price"), note: spec("price_note"), cta: spec("cta") },
  );
  cardOpen.value = true;
  try {
    cardBlocked.value = (await fetchEcomOptions()).offer_card?.unavailable ?? "";
  } catch {
    cardBlocked.value = ""; // 提交时后端还会再查一次
  }
}

// 引导模式：报价 → 拍摄 → 收片。旧作业没有 guided，照旧显示。
const plan = computed(() => job.value?.guided ?? null);
const step = computed(() => ({ script: 1, quote: 1, shoot: 2, done: 3 } as const)[plan.value?.stage ?? "done"]);
const wide = computed(() => !plan.value || plan.value.stage === "script" || plan.value.stage === "done");

async function act(send: (id: string) => Promise<EcomJobDetail>, fallback: string): Promise<void> {
  if (busy.value) return;
  const id = props.id;
  busy.value = "guided";
  error.value = "";
  notice.value = "";
  try {
    const detail = await send(id);
    if (id === props.id) job.value = detail;
  } catch (err) {
    if (id !== props.id) return;
    const message = extractApiError(err, fallback);
    await load(); // 状态可能已经变了，先换成最新的再说明原因
    error.value = message;
  } finally {
    busy.value = "";
    schedule();
  }
}
const footage = (index: number, file: File) => act((id) => uploadEcomFootage(id, index, file), tx("上传实拍失败"));

async function saveCard(next: OfferCard | null): Promise<void> {
  busy.value = "card";
  error.value = "";
  try {
    job.value = await setJobOfferCard(props.id, next);
    cardOpen.value = false;
    notice.value = next ? "" : tx("已去掉价格卡");
    schedule();
  } catch (err) {
    error.value = extractApiError(err, tx("修改价格卡失败"));
  } finally {
    busy.value = "";
  }
}

const costItems = computed(() => job.value?.cost?.items ?? []);
const costLabels: Record<string, string> = {
  image: tx("生图"), video: tx("生成视频"), tts: tx("配音"), llm: tx("脚本"),
};
// Before the pipeline records any cost, show the budget the user asked for.
const budget = computed(() => Number(job.value?.cost?.budget ?? job.value?.spec?.budget_cny ?? 0));
const warnings = computed(() => [
  ...(job.value?.video_problems ?? []).map((w) => tx("成片检查：{0}", [txServer(w)])),
  ...(job.value?.offer_card?.status === "failed" ? [tx("价格卡：{0}", [txServer(job.value.offer_card.error)])] : []),
  ...(job.value?.asset_warnings ?? []),
  ...(job.value?.compliance_flags ?? []).map((w) => tx("合规提示：{0}", [txServer(w)])),
]);

async function load(): Promise<void> {
  const id = props.id;
  try {
    const detail = await fetchEcomJob(id);
    if (id !== props.id) return;
    job.value = detail;
    error.value = "";
  } catch (err) {
    if (id !== props.id) return;
    error.value = extractApiError(err, tx("加载失败"));
  }
  schedule();
}

function schedule(): void {
  if (timer) clearTimeout(timer);
  if (active.value || rendering.value) timer = setTimeout(() => void load(), 3000);
}

// the video keeps its URL: bust the browser cache when the branding or the price card changes
const withVersion = (url: string) => {
  const card = job.value?.offer_card;
  const v = [job.value?.branded?.applied_at, card?.applied && !rendering.value ? card.updated_at : ""].filter(Boolean).join("_");
  return url && v ? `${url}${url.includes("?") ? "&" : "?"}v=${encodeURIComponent(v)}` : url;
};

async function loadKits(): Promise<void> {
  try {
    brandKits.value = (await listBrandKits()).brand_kits;
  } catch {
    brandKits.value = [];
  }
  brandChoice.value = job.value?.branded?.kit_id ?? "";
}

async function applyBrand(): Promise<void> {
  busy.value = "brand";
  error.value = "";
  try {
    job.value = await applyJobBrand(props.id, brandChoice.value || null);
    notice.value = brandChoice.value ? tx("已重新套用品牌包") : tx("已去掉品牌包，现在是原片");
  } catch (err) {
    error.value = extractApiError(err, tx("套用品牌包失败"));
  } finally {
    busy.value = "";
  }
}

async function saveProduct(): Promise<void> {
  busy.value = "product";
  error.value = "";
  try {
    const p = await saveJobAsProduct(props.id);
    savedProductId.value = p.id;
    notice.value = tx("已存入商品库：「{0}」，下次做视频可以直接选它", [p.title]);
  } catch (err) {
    error.value = extractApiError(err, tx("存入商品库失败"));
  } finally {
    busy.value = "";
  }
}

async function resume(): Promise<void> {
  if (!canResume.value || resuming.value) return;
  const id = props.id;
  const original = job.value;
  resuming.value = true;
  try {
    // Failed jobs are no longer polled. Another run may now need reconciliation.
    const current = await fetchEcomJob(id);
    if (id !== props.id || job.value !== original) return;
    job.value = current;
    error.value = "";
    if (!canResume.value) {
      schedule();
      return;
    }
    const detail = await resumeEcomJob(id);
    if (id !== props.id) return;
    job.value = detail;
    schedule();
  } catch (err) {
    if (id !== props.id) return;
    if ((err as { response?: { status?: number } })?.response?.status === 409) {
      if (job.value) job.value.resumable = false;
      await load();
      if (id !== props.id || job.value?.voice_pending) return;
    }
    error.value = extractApiError(err, tx("续跑失败"));
  } finally {
    resuming.value = false;
  }
}

onMounted(async () => {
  await load();
  await loadKits();
});
// the job may finish (and get branded) while this page is open
watch(() => job.value?.status, (status) => {
  if (DESKTOP_MODE && status && !isEcomJobActive(status)) void auth?.load();
});
watch(
  () => job.value?.branded?.kit_id ?? "",
  (kitId) => {
    brandChoice.value = kitId;
  },
);
watch(() => props.id, () => {
  if (timer) clearTimeout(timer);
  job.value = null;
  error.value = "";
  void load();
});
onBeforeUnmount(() => {
  if (timer) clearTimeout(timer);
});
</script>

<template>
  <div class="max-w-6xl mx-auto space-y-6">
    <div>
      <button type="button" class="text-sm text-neutral-500 hover:text-neutral-800" @click="router.push({ name: 'ecom' })">
        {{ tx("← 带货视频") }}
      </button>
      <div class="flex flex-wrap items-center gap-3 mt-2">
        <component :is="plan && plan.stage !== 'script' ? 'p' : 'h1'" :class="plan ? 'text-lg font-semibold text-neutral-900' : 'font-serif text-[34px] leading-tight text-neutral-900'">{{ job?.title || id }}</component>
        <span
          v-if="job"
          data-testid="ecom-status"
          class="px-2 py-0.5 rounded border text-xs font-medium"
          :class="ecomStatusClass(job.status)"
        >
          {{ queueLabel(job.queue) || txServer(job.status_label) }}
        </span>
        <GuidedSteps v-if="plan" :at="step" class="sm:ml-auto" />
        <span v-if="job?.source === 'cli'" class="text-xs text-neutral-500">{{ tx("命令行创建（只读）") }}</span>
      </div>
    </div>

    <div v-if="error" class="rounded-xl bg-rose-50 border border-rose-200 px-4 py-3 text-sm text-rose-700">{{ error }}</div>
    <div v-if="notice" class="rounded-xl bg-emerald-50 border border-emerald-200 px-4 py-2 text-sm text-emerald-700" data-testid="ecom-notice">
      {{ notice }}
    </div>

    <template v-if="job">
      <div
        v-if="job.voice_pending"
        role="alert"
        data-testid="ecom-voice-pending"
        class="rounded-xl bg-amber-50 border border-amber-200 px-4 py-3 text-sm text-amber-900 space-y-1 break-words"
      >
        <p class="font-medium">{{ tx("配音结果待核对，已暂停生成。") }}</p>
        <p>{{ tx("任务编号") }} · {{ job.job_id }}</p>
        <p>{{ job.error ? txServer(job.error) : tx("请核对服务商记录、干声文件和费用，避免重复扣费。") }}</p>
      </div>
      <div
        v-else-if="job.error"
        class="rounded-xl bg-rose-50 border border-rose-200 px-4 py-3 text-sm text-rose-700 flex flex-wrap items-center justify-between gap-3"
      >
        <span>{{ txServer(job.error) }}</span>
      </div>
      <div
        v-if="canResume"
        class="rounded-xl bg-orange-50 border border-orange-200 px-4 py-3 text-sm text-orange-800 flex flex-wrap items-center justify-between gap-3"
      >
        <span>{{ tx("已完成的步骤和已生成的镜头会保留。继续生成时，未完成的步骤可能产生费用。") }}</span>
        <button
          type="button"
          data-testid="ecom-resume"
          :disabled="resuming"
          class="px-3.5 py-1.5 rounded-lg bg-orange-600 hover:bg-orange-700 text-white text-sm"
          @click="resume"
        >
          {{ resuming ? tx("提交中...") : tx("继续生成") }}
        </button>
      </div>

      <GuidedQuote v-if="plan?.stage === 'quote' && job.status === 'waiting'" :key="id" :plan="plan" :images="job.image_urls" :busy="busy !== ''"
        @approve="(payload) => act((i) => approveEcomPlan(i, payload), tx('开拍失败'))" @footage="footage" />
      <GuidedShoot v-else-if="plan?.stage === 'shoot'" :plan="plan" :images="job.image_urls" :status="job.status" :busy="busy !== ''"
        @decide="(index, payload) => act((i) => decideEcomShot(i, index, payload), tx('提交决定失败'))" @footage="footage"
        @proceed="act((i) => continueEcomJob(i), tx('继续失败'))" />
      <GuidedReview v-else-if="plan?.stage === 'done'" :key="job.updated_at" :plan="plan" :busy="busy !== '' || rendering"
        :video="buildAuthorizedAssetUrl(withVersion(job.video_url))" :poster="buildAuthorizedAssetUrl(withVersion(job.cover_url))"
        :download="buildAuthorizedAssetUrl(withVersion(job.download_url))" :review="buildAuthorizedAssetUrl(ecomReviewFileUrl(job.job_id))"
        @decide="(index, payload) => act((i) => decideEcomShot(i, index, payload), tx('提交决定失败'))" @footage="footage"
        @lines="(payload) => act((i) => rewriteEcomLines(i, payload), tx('改台词失败'))" />

      <EcomCanvas v-if="auth?.commercialCanvas && auth.me?.user_id && job.job_id === id && job.source === 'web' && job.status === 'done' && !rendering && !busy"
        :key="JSON.stringify([auth.me.workspace.id, auth.me.user_id, id, job.updated_at, job.branded?.applied_at, job.offer_card?.updated_at])"
        :job="job" :scope="{ workspace_id: auth.me.workspace.id, actor_id: auth.me.user_id }" />
      <div v-if="wide" class="grid grid-cols-1 lg:grid-cols-[320px_1fr] gap-6">
        <div class="space-y-3">
          <div v-if="plan?.stage !== 'done'" class="aspect-[9/16] rounded-2xl overflow-hidden bg-neutral-900 flex items-center justify-center">
            <video
              v-if="job.video_url"
              data-testid="ecom-video"
              :src="buildAuthorizedAssetUrl(withVersion(job.video_url))"
              :poster="job.cover_url ? buildAuthorizedAssetUrl(withVersion(job.cover_url)) : undefined"
              controls
              playsinline
              class="w-full h-full object-contain"
            />
            <div v-else class="text-sm text-neutral-400 px-6 text-center">
              {{ !active ? tx("还没有成片") : job.progress.current ? tx("正在{0}…", [txServer(job.progress.current)]) : tx("正在生成…") }}
            </div>
          </div>
          <a
            v-if="job.download_url && !plan"
            :href="buildAuthorizedAssetUrl(withVersion(job.download_url))"
            class="block text-center px-4 py-2 rounded-lg bg-neutral-900 hover:bg-blue-700 text-white text-sm font-medium"
          >
            {{ tx("下载成片{0}", [job.branded ? tx("（带品牌）") : ""]) }}
          </a>
          <a
            v-if="job.original_video_url"
            :href="buildAuthorizedAssetUrl(`${job.original_video_url}&download=1`)"
            data-testid="ecom-original"
            class="block text-center text-xs text-neutral-500 hover:text-neutral-800"
          >
            {{ job.offer_card?.applied ? tx("下载原片（不带价格卡和品牌）") : tx("下载不带品牌的原片") }}
          </a>

          <section v-if="job.status === 'done' && job.source === 'web'" class="bg-white border border-neutral-200 rounded-2xl p-4 space-y-3" data-testid="ecom-brand-panel">
            <div class="text-sm">
              <span class="text-neutral-500">{{ tx("品牌包：") }}</span>
              <span class="font-medium text-neutral-900">{{ job.branded ? job.branded.kit_name : tx("未加") }}</span>
            </div>
            <div class="flex gap-2">
              <select v-model="brandChoice" data-testid="ecom-brand-choice" class="flex-1 rounded-lg border border-neutral-300 px-2 py-1.5 text-sm bg-white">
                <option value="">{{ tx("不加品牌包") }}</option>
                <option v-for="k in brandKits" :key="k.id" :value="k.id">{{ k.name }}</option>
              </select>
              <button
                type="button"
                :disabled="busy !== '' || rendering || brandChoice === (job.branded?.kit_id ?? '')"
                data-testid="ecom-brand-apply"
                class="px-3 py-1.5 rounded-lg bg-neutral-100 hover:bg-neutral-200 border border-neutral-200 text-sm disabled:opacity-50"
                @click="applyBrand"
              >
                {{ busy === "brand" ? tx("处理中...") : tx("套用") }}
              </button>
            </div>
            <p class="text-[11px] text-neutral-400">{{ tx("本机处理，不重新生成、不花钱。") }}</p>
            <button
              type="button"
              :disabled="busy !== '' || !!savedProductId"
              data-testid="ecom-save-product"
              class="w-full px-3 py-1.5 rounded-lg bg-neutral-100 hover:bg-neutral-200 border border-neutral-200 text-sm disabled:opacity-50"
              @click="saveProduct"
            >
              {{ savedProductId ? tx("已存入商品库") : busy === "product" ? tx("保存中...") : tx("存入商品库") }}
            </button>
          </section>

          <section v-if="!DESKTOP_MODE && job.status === 'done' && job.source === 'web'" class="bg-white border border-neutral-200 rounded-2xl p-4 space-y-3" data-testid="offer-panel">
            <div class="flex items-center justify-between gap-2 text-sm">
              <span>
                <span class="text-neutral-500">{{ tx("结尾价格卡：") }}</span>
                <span class="font-medium text-neutral-900" data-testid="offer-state">{{
                  rendering ? tx("渲染中…") : job.offer_card?.applied ? `¥${job.offer_card.spec.price}` : tx("未加")
                }}</span>
              </span>
              <button v-if="!cardOpen" type="button" data-testid="offer-open" :disabled="busy !== '' || rendering" class="text-sm text-blue-700 hover:underline disabled:opacity-40" @click="openCard">
                {{ job.offer_card ? tx("修改") : tx("加一张") }}
              </button>
            </div>
            <p v-if="rendering" class="text-xs text-neutral-500">{{ tx("约半分钟到几分钟，完成后视频会自动换上。现在播放的还是上一版。") }}</p>
            <template v-if="cardOpen">
              <p v-if="cardBlocked" class="text-xs text-amber-700">{{ txServer(cardBlocked) }}</p>
              <OfferCardForm v-model="card" :title="job.title" :details="spec('details')" :film-price="spec('price')" :disabled="busy !== ''" />
              <div class="flex gap-2">
                <button
                  type="button"
                  data-testid="offer-save"
                  :disabled="busy !== '' || !!cardBlocked || !isCardReady(card)"
                  class="flex-1 px-3 py-1.5 rounded-lg bg-neutral-900 hover:bg-blue-700 text-white text-sm disabled:bg-neutral-200 disabled:text-neutral-500"
                  @click="saveCard(card)"
                >
                  {{ tx("渲染并接到结尾") }}
                </button>
                <button type="button" class="px-3 py-1.5 text-sm text-neutral-500 hover:text-neutral-900" @click="cardOpen = false">{{ tx("取消") }}</button>
              </div>
              <button v-if="job.offer_card" type="button" data-testid="offer-remove" :disabled="busy !== ''" class="text-xs text-neutral-500 hover:text-rose-600" @click="saveCard(null)">
                {{ tx("去掉价格卡") }}
              </button>
            </template>
          </section>
        </div>

        <div class="space-y-6">
          <section v-if="plan?.stage !== 'done'" class="bg-white border border-neutral-200 rounded-2xl p-5 space-y-3">
            <div class="flex items-center justify-between">
              <h2 class="font-serif text-neutral-900">{{ tx("进度") }}</h2>
              <span class="text-sm text-neutral-500">{{ job.progress.percent }}%</span>
            </div>
            <div class="h-2 rounded-full bg-neutral-100 overflow-hidden">
              <div class="h-full bg-gold-500 transition-all" :style="{ width: `${job.progress.percent}%` }" />
            </div>
            <ol class="grid grid-cols-2 sm:grid-cols-4 gap-2 text-sm">
              <li
                v-for="s in job.progress.stages"
                :key="s.key"
                class="px-2.5 py-1.5 rounded-lg border"
                :class="s.done ? 'bg-emerald-50 border-emerald-200 text-emerald-800' : 'bg-neutral-50 border-neutral-200 text-neutral-500'"
              >
                {{ s.done ? "✓" : "·" }} {{ txServer(s.label) }}<span v-if="s.detail" class="text-xs"> {{ s.detail }}</span>
              </li>
            </ol>
          </section>

          <section v-if="warnings.length" class="bg-amber-50 border border-amber-200 rounded-2xl p-5 space-y-2">
            <h2 class="font-serif text-amber-900">{{ tx("需要注意") }}</h2>
            <ul class="list-disc pl-5 text-sm text-amber-900 space-y-1">
              <li v-for="w in warnings" :key="w">{{ txServer(w) }}</li>
            </ul>
          </section>

          <section class="bg-white border border-neutral-200 rounded-2xl p-5 space-y-3">
            <div class="flex items-center justify-between">
              <h2 class="font-serif text-neutral-900">{{ tx("费用") }}</h2>
              <span class="text-sm text-neutral-700">
                ¥{{ Number(job.cost?.total ?? 0).toFixed(2) }}
                <span class="text-neutral-400">{{ tx("/ 预算 ¥{0}", [budget.toFixed(2)]) }}</span>
              </span>
            </div>
            <table v-if="costItems.length" class="w-full text-sm">
              <tbody>
                <tr v-for="(c, i) in costItems" :key="i" class="border-t border-neutral-100">
                  <td class="py-1.5 text-neutral-600">{{ c.note ? txServer(c.note) : costLabels[c.kind] || c.kind }}</td>
                  <td class="py-1.5 text-right text-neutral-800">¥{{ Number(c.amount).toFixed(2) }}</td>
                </tr>
              </tbody>
            </table>
            <p class="text-xs text-neutral-500">{{ tx("按各模型单价估算，以服务商账单为准。") }}</p>
          </section>

          <section v-if="job.shots.length && !plan" class="bg-white border border-neutral-200 rounded-2xl p-5 space-y-3">
            <h2 class="font-serif text-neutral-900">{{ tx("分镜（{0} 镜）", [job.shots.length]) }}</h2>
            <ol class="space-y-2 text-sm">
              <li v-for="s in job.shots" :key="s.index" class="flex gap-3">
                <span class="shrink-0 min-w-20 text-neutral-500">{{ SHOT_ROLE_LABELS[s.role] || s.role }}</span>
                <span class="text-neutral-800">{{ s.narration }}</span>
              </li>
            </ol>
          </section>

          <section v-if="job.image_urls.length" class="bg-white border border-neutral-200 rounded-2xl p-5 space-y-3">
            <h2 class="font-serif text-neutral-900">{{ tx("商品图") }}</h2>
            <div class="grid grid-cols-4 sm:grid-cols-6 gap-2">
              <img
                v-for="u in job.image_urls"
                :key="u"
                :src="buildAuthorizedAssetUrl(u)"
                :alt="tx('商品图')"
                class="aspect-square object-cover rounded-lg border border-neutral-200"
              />
            </div>
          </section>
        </div>
      </div>
    </template>
  </div>
</template>
