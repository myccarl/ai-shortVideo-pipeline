<script setup lang="ts">
import FilePicker from "@/components/FilePicker.vue";
import { computed, onScopeDispose, ref, shallowRef, watch } from "vue";
import type { Order } from "@/api/merchant";
import { listVersions, type OrderVersions, type WebVariant } from "@/api/commercial";
import { listEcomJobs, fetchEcomJob } from "@/api/ecomApi";
import type { EcomJobDetail, EcomJobSummary } from "@/types/ecom";
import client from "@/api/client";
import { options, scope, url } from "@/api/delivery";
import { randomKey } from "@/review/notes";
import { tx } from "@/i18n";
import { canvasRoute, clock, orderRoute, problem, variantNames, versionTitle, visibleVariant } from "./labels";
import { useTransfer, validateVersions } from "./transfer";
import SourceSummary from "./SourceSummary.vue";
import BusinessDesk from "./BusinessDesk.vue";
import ReviewDesk from "./ReviewDesk.vue";

const props = defineProps<{ order: Order; job?: EcomJobDetail }>();
const { order, job } = props;
const { requestId, attempt, error, checking, submitting, preview, accepted, absent, reset, inspect,
  confirm, verify, dismiss, retry, parked, recall } = useTransfer(order, load);
const state = shallowRef<OrderVersions>();
const versions = computed(() => [...state.value?.versions ?? []].sort((a,b) => b.version - a.version));
const confirmed = computed(() => state.value?.reviews?.find(r => r.confirmed_at));
const sent = computed(() => state.value?.reviews?.find(r => r.id === state.value?.active_review_id));
const latest = computed(() => versions.value[0]);
const loading = ref(false);
const clips = ref(false);
let cutRequest = "";
watch([latest, clips], () => { cutRequest = ""; });
async function recut() {
  if (loading.value || !latest.value || !state.value) return;
  const s = state.value, v = latest.value;
  cutRequest ||= randomKey();
  error.value = "";
  loading.value = true;
  try {
    await client.post(url(s)+"/recut", {
      ...scope(s,cutRequest), brief_version:s.brief_version, parent_version:v.version, fingerprint:v.fingerprint,
      variant:v.variant, job_id:v.job_id, replace_clips:clips.value,
    }, options());
    await load();
  } catch(e) { error.value = problem(e).message; }
  finally { loading.value = false; }
}
const mode = ref<"web" | "upload" | "">(job ? "web" : "");
const jobs = shallowRef<EcomJobSummary[]>([]);
const web = shallowRef<EcomJobDetail | undefined>(job);
const variant = ref<WebVariant>(job ? visibleVariant(job) : "original");
const manual = computed(() => order.grants.filter(g => g.kind === "manual" && g.selected && g.effective.includes("production")));
const grantId = ref("");
const file = shallowRef<File>();
const jobLookup = ref("");
const parent = computed(() => versions.value.find(v => v.version === preview.value?.parent_version));
const existing = computed(() => versions.value.find(v => v.project_id === preview.value?.existing_project_id));
const existingBrief = computed(() => preview.value?.existing_brief_version ?? existing.value?.brief_version);
const existingAvailable = computed(() => existing.value?.available &&
  existing.value.brief_version === existingBrief.value && existing.value.fingerprint === preview.value?.fingerprint);
const sameSource = computed(() => {
  const item = preview.value;
  if (item?.job_id && !item.existing_project_id) {
    return versions.value.find(v => v.available && v.version < (item.parent_version ?? 0) &&
      v.job_id === item.job_id && v.variant === item.variant && v.fingerprint !== item.fingerprint);
  }
});
const ready = computed(() => state.value?.revision === order.revision && state.value.brief_status === "confirmed");
const parentMatches = computed(() => preview.value && (latest.value?.version ?? null) === preview.value.parent_version);
const reviewed = ref(false);
watch(preview, () => { reviewed.value = false; }, { flush: "sync" });
watch(reviewed, ok => { if (!ok) accepted.value = false; }, { flush: "sync" });
const canConfirm = computed(() => reviewed.value && !!preview.value && ready.value && !checking.value && !loading.value &&
  preview.value.brief_version === state.value?.brief_version && parentMatches.value && !preview.value.existing_project_id);
const canRetry = computed(() => {
  const item = attempt.value;
  if (!item || !ready.value || loading.value || item.input.fields.expected_revision !== order.revision ||
      state.value?.brief_version !== item.input.fields.brief_version ||
      (latest.value?.version ?? null) !== item.parent) return false;
  if (!item.input.file) return true;
  const grant = item.input.fields.grant_id;
  return manual.value.some(g => g.id === grant);
});
let seq = 0;
onScopeDispose(() => { seq++; });
watch([mode, variant, grantId, file], reset, { flush: "sync" });

// Once a request hides the file picker, the only remaining copy of the file
// belongs to that exact request. A failed or abandoned transfer starts empty.
watch(requestId, id => { if (id) file.value = undefined; }, { flush: "sync" });

async function load() {
  const token = ++seq;
  accepted.value = false;
  loading.value = true;
  error.value = "";
  try {
    const data = await listVersions(order.id);
    if (token !== seq) return;
    state.value = validateVersions(data, order);
  } catch (e) { if (seq === token) error.value = problem(e).message; }
  finally {
    if (seq === token) {
      accepted.value = false;
      loading.value = false;
    }
  }
}
void load();

async function switchMode(next: "web" | "upload" | "") {
  if (job || submitting.value || requestId.value) return;
  const token = ++seq;
  loading.value = false;
  mode.value = next;
  web.value = file.value = undefined;
  grantId.value = jobLookup.value = "";
  if (next !== "web") return;
  loading.value = true;
  jobs.value = [];
  try {
    const data = await listEcomJobs();
    if (seq === token) jobs.value = data.filter(j => j.status === "done" && j.source === "web");
  } catch (e) { if (seq === token) error.value = problem(e).message; }
  finally { if (seq === token) loading.value = false; }
}

function changeLookup(value: string) {
  seq++;
  loading.value = false;
  web.value = undefined;
  jobLookup.value = value;
  reset();
}

async function selectJob(id: string, direct = false) {
  changeLookup(direct ? id : "");
  const token = seq;
  if (direct && !/^web-[a-zA-Z0-9_-]{1,76}$/.test(id)) {
    error.value = tx("请输入完整的 Web 任务编号，最长 80 个字符。");
    return;
  }
  if (!id) { loading.value = false; return; }
  loading.value = true;
  try {
    const data = await fetchEcomJob(id);
    if (seq !== token) return;
    if (data.job_id !== id || data.source !== "web" || data.status !== "done") {
      error.value = tx("请核对任务编号，仅支持已完成的 Web 任务。");
      return;
    }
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
async function check() {
  if (!ready.value || !state.value || loading.value) return;
  const fields = { workspace_id: order.workspace_id, actor_id: order.actor_id,
    expected_revision: order.revision, brief_version: state.value.brief_version };
  const data = mode.value === "web" && web.value
    ? await inspect({ fields: { ...fields, job_id: web.value.job_id, variant: variant.value } })
    : mode.value === "upload" && file.value && manual.value.some(g => g.id === grantId.value)
      ? await inspect({ fields: { ...fields, grant_id: grantId.value, parent_version: latest.value?.version ?? 0 }, file: file.value })
      : undefined;
  if (data && (data.existing_project_id ? !existingAvailable.value : !parentMatches.value)) await load();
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
        <div><dt>{{ tx("送审稿") }}</dt><dd>{{ sent ? 'V' + sent.version : '—' }}</dd></div>
        <div><dt>{{ tx("客户确认稿") }}</dt><dd>{{ state.approved_package_id?.slice(0,12) || '—' }}</dd></div>
      </dl>
      <p v-if="!job && confirmed" class="text-sm text-gold-700">
        {{ tx("已确认 V{0} 的修改", [confirmed.version]) }} · {{ tx("仅确认修改结果，不代表终审或交付。") }}
      </p>
      <details v-if="!job && latest?.available && latest.job_id && latest.has_card && latest.assets.original && state.brief_status==='confirmed'">
        <summary>{{ tx("按最新简报重做价格卡") }} · V{{ latest.version }} → V{{ latest.version + 1 }}</summary>
        <p>{{ order.fields.product }} · ¥{{ order.fields.price_cny }} · {{ tx("本机重做文字尾卡，保留主片声音和原品牌图层。请核对画面、口播、字幕及封面中的旧价。") }}</p>
        <label><input type="checkbox" v-model="clips" :disabled="loading" />
          {{ tx("同时替换简报中的实拍镜头（覆盖整镜画面，移除该镜原贴字，实拍静音）") }}
        </label>
        <button class="primary" :disabled="loading" data-testid="recut" @click="recut">{{ tx("另存内部稿 · ¥0") }}</button>
      </details>
      <ReviewDesk :product="order.fields.product" v-if="!job && state.reviews && latest" :key="order.id" :state="state" :versions="versions" :rounds="order.fields.rounds"
        :loading="loading" @refresh="load" />
      <BusinessDesk v-if="!job && state.reviews && state.approver !== undefined" :state="state" />
      <ul v-if="versions.length" class="divide-y divide-neutral-200">
        <li v-for="v in versions" :key="v.project_id" class="flex items-center justify-between gap-2 flex-wrap py-2">
          <span>V{{ v.version }} · {{ tx("简报") }} V{{ v.brief_version }}
            <template v-if="v.available">
              <template v-if="versionTitle(v) !== variantNames[v.variant]"> · {{ versionTitle(v) }}</template>
              · {{ variantNames[v.variant] }} · {{ clock(v.duration_ms) }}
            </template>
            <small v-if="v.parent_version">← V{{ v.parent_version }}</small>
          </span>
          <RouterLink v-if="v.available" :to="canvasRoute(v.project_id)" class="underline text-gold-700">{{ tx("打开画布") }} ↗</RouterLink>
          <b v-else class="text-amber-700">{{ v.bundle_status === "damaged"
            ? tx("独立副本缺失或损坏，请核对备份，暂不可播放。") : tx("来源不可用，请核对授权与文件。") }}</b>
        </li>
      </ul>
    </template>
    <p v-if="loading" role="status">{{ tx("加载中…") }}</p>
    <div v-if="!requestId && parked.length" class="space-y-1 text-xs text-amber-700">
      <p>{{ tx("以下请求仅保留编号，可再次核对结果。返回预检不会撤销原请求。") }}</p>
      <button v-for="id in parked" :key="id" type="button" :disabled="checking || loading"
        data-testid="canvas-recall" @click="recall(id)">{{ tx("核对结果") }} · {{ id }}</button>
    </div>
    <div v-if="requestId" class="flex flex-wrap items-center gap-2">
      <span>{{ submitting ? tx("正在核对…") : tx("上次导入结果待核对") }}</span>
      <p class="w-full text-xs">{{ tx("工单") }} {{ order.id }} · {{ tx("请求号") }} {{ requestId }}</p>
      <div v-if="attempt" class="w-full space-y-1 text-sm" data-testid="canvas-pending-source">
        <p v-if="attempt.input.file">{{ tx("授权成片") }} · {{ attempt.input.file.name }} ·
          {{ tx("制作授权") }} {{ attempt.input.fields.grant_id }}</p>
        <p v-else>{{ tx("来源任务") }} · {{ attempt.input.fields.job_id }} · {{ variantNames[attempt.input.fields.variant] }}</p>
        <p>{{ tx("简报") }} V{{ attempt.input.fields.brief_version }} · {{ tx("父版本") }}
          {{ attempt.parent ? 'V' + attempt.parent : tx("无（首稿）") }}</p>
        <p v-if="canRetry" class="text-amber-700">{{ tx("重试将原样提交上方来源和原请求号。") }}</p>
        <p v-else-if="!loading && !submitting" class="text-amber-700">{{ tx("当前工单、授权或父版本与上次提交不一致，请先核对结果。") }}</p>
      </div>
      <button type="button" :disabled="submitting" data-testid="canvas-verify" @click="verify">{{ tx("核对结果") }}</button>
      <p v-if="absent" role="status" class="text-amber-700">{{ tx("暂未查到回执，原请求可能仍在处理，请稍后再次核对。") }}</p>
      <button v-if="canRetry" type="button" :disabled="submitting" data-testid="canvas-retry" @click="canRetry && retry()">{{ tx("用原请求重试") }}</button>
      <button v-if="!submitting" type="button" data-testid="canvas-dismiss" :disabled="submitting" @click="dismiss">{{ tx("返回预检") }}</button>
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
        <template v-if="mode === 'web' && !job">
          <label>{{ tx("最近 50 条中的已完成带货任务") }}
            <select :value="jobLookup ? '' : web?.job_id || ''"
              @change="selectJob(($event.target as HTMLSelectElement).value)" data-testid="canvas-job-list">
              <option value="">{{ jobs.length ? tx("选择任务") : tx("近期无可用任务，请按完整编号查找") }}</option>
              <option v-for="j in jobs" :key="j.job_id" :value="j.job_id">{{ j.title }} · {{ j.job_id }}</option>
            </select>
          </label>
          <div class="flex flex-wrap gap-2 items-end">
            <label class="flex-1">{{ tx("按完整任务编号查找") }}
              <input type="text" placeholder="web-…" :value="jobLookup" data-testid="canvas-job-number"
                class="min-w-0 w-full border border-neutral-200 p-2" @input="changeLookup(($event.target as HTMLInputElement).value)"
                @keydown.enter.prevent="selectJob(jobLookup.trim(), true)" />
            </label>
            <button type="button" data-testid="canvas-lookup" :disabled="loading || !jobLookup.trim()"
              @click="selectJob(jobLookup.trim(), true)">{{ tx("查找任务") }}</button>
          </div>
        </template>
        <template v-if="web">
          <p class="text-xs text-neutral-500">{{ tx("核对来源编号与制作许可。补录清单应覆盖本任务，凭据指向其他任务时请先修正并重新确认简报。") }}</p>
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
          <p class="text-xs text-neutral-500">{{ tx("补录首稿须选择原片对应的许可。请为不同来源或另行授权的新版登记相符凭据，再重新确认简报。") }}</p>
          <p v-if="!manual.length" class="text-amber-700">{{ tx("请先在本单登记有效的手工素材制作授权。") }}</p>
          <template v-else>
            <label>{{ tx("制作授权") }}
              <select v-model="grantId" data-testid="canvas-grant">
                <option value="">{{ tx("选择授权") }}</option>
                <option v-for="g in manual" :key="g.id" :value="g.id">{{ [g.name, g.source_id, g.id].filter(Boolean).join(" · ") }}</option>
              </select>
            </label>
            <label>{{ tx("完整成片") }} · MP4 ≤ 256 {{ tx("MiB") }}
              <FilePicker accept=".mp4,video/mp4" data-testid="canvas-file" @change="selectFile" />
            </label>
          </template>
        </template>
        <div v-if="web || (mode === 'upload' && manual.length)" class="flex flex-wrap items-center gap-3">
          <button type="button" data-testid="canvas-inspect" @click="check"
            :disabled="checking || loading || (!web && (!grantId || !file))">{{ checking ? tx("正在核对…") : tx("只读预检") }}</button>
          <span class="text-neutral-500 text-xs">{{ tx("脚本") }} V{{ state.brief_version }} · {{ tx("不调用模型，不改原任务") }}</span>
        </div>
        <div v-if="preview" class="space-y-3 border-t border-neutral-200 pt-3" data-testid="canvas-preview">
          <div v-if="!preview.existing_project_id && preview.parent_version" class="space-y-2 border-l-2 border-amber-500 pl-3" data-testid="canvas-diff">
            <p>{{ tx("父版本") }} V{{ preview.parent_version }}</p>
            <template v-if="parent?.available">
              <p>{{ versionTitle(parent) }} · {{ tx("简报") }} V{{ parent.brief_version }}</p>
              <SourceSummary :source="parent" />
            </template>
            <p v-else-if="parent" class="text-amber-700">{{ tx("来源不可用，请核对授权与文件。") }}</p>
            <details v-if="sameSource" data-testid="canvas-prior">
              <summary class="cursor-pointer">{{ tx("同任务历史稿，仅供对照") }} V{{ sameSource.version }}</summary>
              <SourceSummary :source="sameSource" />
            </details>
          </div>
          <p v-if="!preview.existing_project_id && !loading && !parentMatches" class="text-amber-700">
            {{ tx("版本列表与预检父稿不一致，请刷新列表并重新预检。") }}</p>
          <p v-if="preview.reauthorization_of" class="text-amber-700">
            {{ tx("将按新凭据另建版本，原稿 V{0} 的授权状态保持不变。", [preview.reauthorization_of]) }}</p>
          <p class="font-medium">{{ tx("本次所选") }} · {{ tx("当前简报") }} V{{ preview.brief_version }}</p>
          <p class="text-xs">{{ tx("工单价格") }} · {{ order.fields.price_cny ? "¥" + order.fields.price_cny : tx("未标价") }}</p>
          <SourceSummary :source="preview" :interactive="!preview.existing_project_id" @reviewed="reviewed = $event" />
          <p>{{ tx("新增费用") }} ¥{{ Number(preview.incremental_cny).toFixed(2) }}</p>
          <template v-if="preview.existing_project_id">
            <p data-testid="canvas-binding">{{ tx("已有稿所属简报") }} {{ existingBrief ? "V" + existingBrief : tx("未核实") }}</p>
            <p v-if="existingBrief !== preview.brief_version" class="text-amber-700">
              {{ tx("仅可查看历史稿，不能据此确认当前简报。") }}</p>
            <p v-if="!loading && !existingAvailable" class="text-amber-700">{{ tx("来源不可用，请核对授权与文件。") }}</p>
            <RouterLink v-else-if="!loading && !error" :to="canvasRoute(preview.existing_project_id)"
              class="underline text-gold-700">{{ existingBrief === preview.brief_version
                ? tx("已有相同来源，打开现有画布") : tx("打开历史画布") }} ↗</RouterLink>
          </template>
          <template v-else>
            <label class="attest"><input type="checkbox" v-model="accepted" :disabled="!canConfirm" data-testid="canvas-attest" />
              {{ tx("我已核对成片与本工单、确认脚本及素材授权一致。") }}</label>
            <button type="button" class="accent" data-testid="canvas-confirm" :disabled="!accepted || !canConfirm"
              @click="canConfirm && confirm(latest)">{{ preview.parent_version ? tx("保留原稿，另建工作稿") : tx("确认导入并打开画布") }}</button>
          </template>
        </div>
      </div>
    </template>
    <button v-if="state && !requestId && !loading && (error || (preview && !preview.existing_project_id && !parentMatches))"
      type="button" data-testid="canvas-refresh" @click="reset(); load()">{{ tx("刷新版本列表") }}</button>
    <p v-if="error" role="alert" class="text-rose-700 whitespace-pre-line">{{ error }}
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
