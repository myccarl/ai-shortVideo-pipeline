<script setup lang="ts">
import { computed, onScopeDispose, ref, shallowRef, watch } from "vue";
import type { Order } from "@/api/merchant";
import { listVersions, type OrderVersions, type WebVariant } from "@/api/commercial";
import { listEcomJobs, fetchEcomJob } from "@/api/ecomApi";
import type { EcomJobDetail, EcomJobSummary } from "@/types/ecom";
import { tx } from "@/i18n";
import { canvasRoute, clock, orderRoute, problem, sameUser, variantNames, visibleVariant } from "./labels";
import { useTransfer } from "./transfer";
import SourceSummary from "./SourceSummary.vue";

const props = defineProps<{ order: Order; job?: EcomJobDetail }>();
const { order, job } = props;
const { requestId, attempt, error, checking, submitting, preview, accepted, absent, reset, inspect,
  confirm, verify, dismiss, retry } = useTransfer(order);
const state = shallowRef<OrderVersions>();
const versions = computed(() => [...state.value?.versions ?? []].sort((a,b) => b.version - a.version));
const latest = computed(() => versions.value[0]);
const loading = ref(false);
const mode = ref<"web" | "upload" | "">(job ? "web" : "");
const jobs = shallowRef<EcomJobSummary[]>([]);
const web = shallowRef<EcomJobDetail | undefined>(job);
const variant = ref<WebVariant>(job ? visibleVariant(job) : "original");
const manual = computed(() => order.grants.filter(g => g.kind === "manual" && g.selected && g.effective.includes("production")));
const grantId = ref("");
const file = shallowRef<File>();
const previous = computed(() => {
  if (!preview.value || preview.value.existing_project_id) return;
  const candidate = versions.value.find(v => v.available && v.job_id === preview.value?.job_id &&
    v.variant === preview.value?.variant) ?? (latest.value?.available ? latest.value : undefined);
  if (candidate && candidate.fingerprint !== preview.value.fingerprint) return candidate;
});
const ready = computed(() => state.value?.revision === order.revision && state.value.brief_status === "confirmed");
let seq = 0;
onScopeDispose(() => { seq++; });
watch([mode, variant, grantId, file], reset, { flush: "sync" });

async function load() {
  const token = ++seq;
  loading.value = true;
  error.value = "";
  try {
    const data = await listVersions(order.id);
    if (token !== seq) return;
    if (!sameUser(data, order) || data.order_id !== order.id ||
        data.versions.some(v => v.order_id !== order.id || !sameUser(v, order))) throw Error();
    state.value = data;
  } catch (e) { if (seq === token) error.value = problem(e).message; }
  finally { if (seq === token) loading.value = false; }
}
void load();

async function switchMode(next: "web" | "upload" | "") {
  if (job || submitting.value || requestId.value) return;
  const token = ++seq;
  loading.value = false;
  mode.value = next;
  web.value = file.value = undefined;
  grantId.value = "";
  if (next !== "web") return;
  loading.value = true;
  jobs.value = [];
  try {
    const data = await listEcomJobs();
    if (seq === token) jobs.value = data.filter(j => j.status === "done" && j.source === "web");
  } catch (e) { if (seq === token) error.value = problem(e).message; }
  finally { if (seq === token) loading.value = false; }
}

async function selectJob(e: Event) {
  reset();
  const token = ++seq;
  web.value = undefined;
  const id = (e.target as HTMLSelectElement).value;
  if (!id) { loading.value = false; return; }
  loading.value = true;
  try {
    const data = await fetchEcomJob(id);
    if (seq !== token) return;
    if (data.job_id !== id || data.source !== "web" || data.status !== "done") throw Error();
    web.value = data;
    variant.value = visibleVariant(data);
  } catch (e) { if (seq === token) error.value = problem(e).message; }
  finally { if (seq === token) loading.value = false; }
}
function selectFile(e: Event) {
  reset();
  const input = e.target as HTMLInputElement;
  const selected = input.files?.[0];
  file.value = undefined;
  if (!selected) return;
  if (!/\.mp4$/i.test(selected.name) || selected.size === 0 || selected.size > 256 * 1024 * 1024) {
    input.value = "";
    error.value = tx("请选择有效 MP4 文件，最大 256 MiB。");
    return;
  }
  file.value = selected;
}
function check() {
  if (!ready.value || !state.value || loading.value) return;
  const fields = { workspace_id: order.workspace_id, actor_id: order.actor_id,
    expected_revision: order.revision, brief_version: state.value.brief_version };
  if (mode.value === "web" && web.value) {
    return inspect({ fields: { ...fields, job_id: web.value.job_id, variant: variant.value } });
  }
  if (mode.value === "upload" && file.value && manual.value.some(g => g.id === grantId.value)) {
    return inspect({ fields: { ...fields, grant_id: grantId.value, parent_version: latest.value?.version ?? 0 },
      file: file.value });
  }
}
</script>

<template>
  <section class="bridge border border-neutral-200 bg-neutral-50 p-4 space-y-4 text-sm" data-testid="canvas-transfer">
    <header class="flex items-center justify-between flex-wrap gap-2">
      <h3 class="font-medium text-gold-700">{{ tx("商业画布") }}</h3>
      <span class="text-xs text-neutral-500">{{ order.fields.product }} · {{ order.id }}</span>
    </header>
    <template v-if="state">
      <dl v-if="!job" class="grid grid-cols-2 md:grid-cols-4 gap-3">
        <div><dt>{{ tx("来源任务") }}</dt><dd>{{ latest?.available ? latest.job_id || tx("授权成片") : '—' }}</dd></div>
        <div><dt>{{ tx("当前工作稿") }}</dt><dd>{{ latest ? 'V' + latest.version : '—' }}</dd></div>
        <div><dt>{{ tx("送审稿") }}</dt><dd>{{ state.active_review_id || '—' }}</dd></div>
        <div><dt>{{ tx("客户确认稿") }}</dt><dd>{{ state.approved_package_id || '—' }}</dd></div>
      </dl>
      <ul v-if="versions.length" class="divide-y divide-neutral-200">
        <li v-for="v in versions" :key="v.project_id" class="flex items-center justify-between gap-2 flex-wrap py-2">
          <span>V{{ v.version }} · {{ v.title }} · {{ variantNames[v.variant] }} · {{ clock(v.duration_ms) }}
            <small v-if="v.parent_version">← V{{ v.parent_version }}</small>
          </span>
          <RouterLink v-if="v.available" :to="canvasRoute(v.project_id)" class="underline text-gold-700">{{ tx("打开画布") }} ↗</RouterLink>
          <b v-else class="text-amber-700">{{ tx("来源不可用，请核对授权与文件。") }}</b>
        </li>
      </ul>
    </template>
    <p v-if="loading" role="status">{{ tx("加载中…") }}</p>
    <div v-if="requestId" class="flex flex-wrap items-center gap-2">
      <span>{{ submitting ? tx("正在核对…") : tx("上次导入结果待核对") }}</span>
      <button type="button" :disabled="submitting" data-testid="canvas-verify" @click="verify">{{ tx("核对结果") }}</button>
      <p v-if="absent" role="status" class="text-amber-700">{{ tx("暂未查到回执，原请求可能仍在处理，请稍后再次核对。") }}</p>
      <button v-if="attempt" type="button" :disabled="submitting" data-testid="canvas-retry" @click="retry">{{ tx("用原请求重试") }}</button>
      <button v-else-if="absent" type="button" :disabled="submitting" @click="dismiss">{{ tx("返回预检") }}</button>
    </div>
    <div v-else-if="state && !ready" class="text-amber-700">
      {{ state.revision !== order.revision ? tx("工单已变更，请刷新。") : tx("请先确认当前门店简报与脚本。") }}
      <RouterLink v-if="job" class="underline" :to="orderRoute(order.id)">{{ tx("回到工单") }}</RouterLink>
    </div>
    <template v-else-if="state && ready">
      <div v-if="!job" class="flex flex-wrap gap-2">
        <button v-if="mode !== 'web'" type="button" class="accent" @click="switchMode('web')" data-testid="canvas-web">{{ tx("转到画布精修") }}</button>
        <button v-if="mode !== 'upload'" type="button" @click="switchMode('upload')" data-testid="canvas-upload">{{ tx("导入授权 MP4") }}</button>
        <button v-if="mode" type="button" @click="switchMode('')">{{ tx("取消") }}</button>
      </div>
      <div v-if="mode" class="space-y-3">
        <label v-if="mode === 'web' && !job">{{ tx("已完成的带货任务") }}
          <select :value="web?.job_id || ''" @change="selectJob" data-testid="canvas-job-list">
            <option value="">{{ jobs.length ? tx("选择任务") : tx("暂无可用任务") }}</option>
            <option v-for="j in jobs" :key="j.job_id" :value="j.job_id">{{ j.title }} · {{ j.job_id }}</option>
          </select>
        </label>
        <template v-if="web">
          <p>{{ web.title }} · {{ web.job_id }}</p>
          <label>{{ tx("选择要保留的成片版本") }}
            <select v-model="variant" data-testid="canvas-variant">
              <option value="original">{{ variantNames.original }}</option>
              <option v-if="web.offer_card?.applied" value="card">{{ variantNames.card }}</option>
              <option v-if="web.branded" value="branded">{{ variantNames.branded }} · {{ web.branded.kit_name }}</option>
            </select>
          </label>
          <p class="text-xs text-neutral-500">{{ tx("当前可见版") }} · {{ variantNames[visibleVariant(web)] }}</p>
        </template>
        <template v-if="mode === 'upload'">
          <p v-if="latest" class="font-medium">{{ tx("在 V{0} 上追加人工新版，保留旧稿。", [latest.version]) }}</p>
          <p v-if="!manual.length" class="text-amber-700">{{ tx("请先在本单登记有效的手工素材制作授权。") }}</p>
          <template v-else>
            <label>{{ tx("制作授权") }}
              <select v-model="grantId" data-testid="canvas-grant">
                <option value="">{{ tx("选择授权") }}</option>
                <option v-for="g in manual" :key="g.id" :value="g.id">{{ g.name }} · {{ g.id }}</option>
              </select>
            </label>
            <label>{{ tx("完整成片") }} · MP4 ≤ 256 MiB
              <input type="file" accept=".mp4,video/mp4" data-testid="canvas-file" @change="selectFile" />
            </label>
          </template>
        </template>
        <div v-if="web || (mode === 'upload' && manual.length)" class="flex flex-wrap items-center gap-3">
          <button type="button" data-testid="canvas-inspect" @click="check"
            :disabled="checking || loading || (!web && (!grantId || !file))">{{ checking ? tx("正在核对…") : tx("只读预检") }}</button>
          <span class="text-neutral-500 text-xs">{{ tx("脚本") }} V{{ state.brief_version }} · {{ tx("不调用模型，不改原任务") }}</span>
        </div>
        <div v-if="preview" class="space-y-3 border-t border-neutral-200 pt-3" data-testid="canvas-preview">
          <div v-if="previous" class="space-y-2 border-l-2 border-amber-500 pl-3" data-testid="canvas-diff">
            <p>{{ tx("来源已变化，将另建工作稿。此前版本") }} V{{ previous.version }}</p>
            <SourceSummary :source="previous" />
            <p class="font-medium">{{ tx("本次所选") }}</p>
          </div>
          <SourceSummary :source="preview" />
          <p>{{ tx("新增费用") }} ¥{{ Number(preview.incremental_cny).toFixed(2) }}</p>
          <RouterLink v-if="preview.existing_project_id" :to="canvasRoute(preview.existing_project_id)"
            class="underline text-gold-700">{{ tx("已有相同来源，打开现有画布") }} ↗</RouterLink>
          <template v-else>
            <label class="attest"><input type="checkbox" v-model="accepted" data-testid="canvas-attest" />
              {{ tx("我已核对成片与本工单、确认脚本及素材授权一致。") }}</label>
            <button type="button" class="accent" data-testid="canvas-confirm" :disabled="!accepted || checking"
              @click="confirm">{{ previous ? tx("保留原稿，另建工作稿") : tx("确认导入并打开画布") }}</button>
          </template>
        </div>
      </div>
    </template>
    <p v-if="error" role="alert" class="text-rose-700">{{ error }}
      <button v-if="!state" type="button" @click="load">{{ tx("重试") }}</button>
    </p>
  </section>
</template>

<style scoped>
.bridge { min-width: 0; overflow-wrap: anywhere; }
.bridge dt { @apply mb-1 text-xs text-neutral-500; }
.bridge button { @apply border border-neutral-300 text-neutral-800 px-3 py-2 hover:bg-neutral-100; }
.bridge button.accent { @apply bg-gold-300 text-ink border-transparent font-semibold hover:bg-gold-700; }
.bridge button:disabled { @apply opacity-50 cursor-not-allowed; }
.bridge label { @apply grid gap-1.5 min-w-0; }
.bridge .attest { @apply flex items-center gap-2; }
.bridge select { @apply bg-ink text-neutral-900 p-2.5 border border-neutral-200 min-w-0 max-w-full w-full; }
</style>
