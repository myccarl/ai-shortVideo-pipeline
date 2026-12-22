<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import client from "@/api/client";
import { buildAuthorizedAssetUrl, extractApiError } from "@/api/webApi";

interface BatchActionView {
  id: string;
  action_key: string;
  seq: number;
  kind: string;
  owner_label: string;
  consumers: string[];
  target_node: string;
  order_id: string | null;
  task_id: string | null;
  state: string;
  limit_cny: number;
  settled_cny: number | null;
  unverified_cny: number;
  released_cny: number;
  frozen_cny: number;
  receipt: Record<string, unknown>;
}

interface VariantQuoteView {
  label: string;
  branch_id: string;
  branch_revision: number;
  factor: string;
  title: string;
  new_image_count: number;
  new_video_count: number;
  new_voice_count: number;
  gross_limit_cny: number;
  owned_limit_cny: number;
  reused_items: Array<Record<string, unknown>>;
  shared_refs: Array<{ action_key: string; owner_label: string; saved_cny: number }>;
  bgm?: Record<string, unknown> | null;
  total_seconds: number;
}

interface BatchQuoteData {
  quote_id: string;
  input_hash: string;
  rule_version: string;
  rate_version: string;
  is_simulated: boolean;
  transition: string;
  control: {
    label: string;
    branch_id: string;
    branch_revision: number;
    final_asset_id: string;
    final_sha256: string;
    new_cost_cny: number;
    history_paid_cny: number | null;
    known_history_subtotal_cny: number;
  };
  variants: Record<string, VariantQuoteView>;
  actions: Array<{
    action_key: string;
    kind: string;
    owner_label: string;
    consumers: string[];
    target_node: string;
    limit_cny: number;
  }>;
  shared_savings_cny: number;
  history_paid_cny: number | null;
  known_history_subtotal_cny: number;
  unknowns: Array<{ scope: string; field: string; reason: string }>;
  total_limit_cny: number;
  project_remaining_cny: number | null;
  workspace_remaining_cny: number | null;
  can_confirm: boolean;
  affordable: boolean;
  blockers: string[];
}

interface BatchData {
  id: string;
  experiment_id: string;
  request_id: string;
  quote_id: string;
  status: string;
  is_simulated: boolean;
  total_limit_cny: number;
  confirmed_cny: number;
  settled_cny: number;
  unverified_cny: number;
  released_cny: number;
  frozen_cny: number;
  conservation_ok: boolean;
  outcome: {
    sequence?: number;
    variants?: Record<
      string,
      {
        status: string;
        asset_id?: string;
        sha256?: string;
        measured_sec?: number;
        branch_id?: string;
        branch_revision?: number;
        error?: string;
        dry_voices?: Array<Record<string, unknown>>;
        bgm?: Record<string, unknown> | null;
        pcm_vs_r?: { identical?: boolean; rms_diff?: number; max_abs_diff?: number } | null;
      }
    >;
  };
  actions: BatchActionView[];
  created_at: string | null;
}

const props = defineProps<{
  projectId: string;
  experimentId: string;
  demo?: boolean;
}>();

const base = computed(
  () =>
    `/api/v1/web/projects/${encodeURIComponent(props.projectId)}/experiments/${encodeURIComponent(props.experimentId)}`,
);

const quote = ref<BatchQuoteData | null>(null);
const batches = ref<BatchData[]>([]);
const activeBatch = computed(() => batches.value[0] || null);
const quoting = ref(false);
const confirming = ref(false);
const acting = ref(false);
const error = ref("");
const notice = ref("");
const unresolvedNotice = ref("");
let pendingConfirm: { quote_id: string; request_id: string; payload: Record<string, unknown> } | null = null;
let pollTimer: ReturnType<typeof setTimeout> | null = null;
let unmounted = false;
let loadSeq = 0;

const statusLabel: Record<string, string> = {
  queued: "排队中",
  running: "执行中",
  completed: "已完成",
  partial_failed: "部分失败",
  failed: "失败",
  cancelled: "已取消",
  unverified: "待核实",
  expired: "已过期",
};

const kindLabel: Record<string, string> = {
  image: "生图",
  review: "评审",
  video: "视频",
  voice: "配音(干声)",
  captions: "字幕",
  bgm: "音乐校验",
  mix: "混音",
  post: "最终合成",
};

const stateLabel: Record<string, string> = {
  ready: "待执行",
  submitting: "提交中",
  submitted: "已提交",
  done: "已完成",
  failed: "失败",
  cancelled: "已取消",
  unknown: "待核实",
  released: "已释放",
};

function fmtMoney(v: number | null | undefined): string {
  if (v === null || v === undefined) return "未知";
  return `¥${Number(v).toFixed(2)}`;
}

function stopPoll() {
  if (pollTimer) {
    clearTimeout(pollTimer);
    pollTimer = null;
  }
}

function schedulePollIfActive() {
  stopPoll();
  if (unmounted) return;
  if (activeBatch.value && (activeBatch.value.status === "queued" || activeBatch.value.status === "running")) {
    pollTimer = setTimeout(() => {
      void loadBatches();
    }, 1000);
  }
}

async function loadBatches() {
  const seq = ++loadSeq;
  try {
    const { data } = await client.get(`${base.value}/batches`);
    if (unmounted || seq !== loadSeq) return;
    batches.value = data.batches || [];
    if (pendingConfirm && batches.value.some((b) => b.request_id === pendingConfirm?.request_id)) {
      pendingConfirm = null;
      unresolvedNotice.value = "";
      quote.value = null;
    }
    schedulePollIfActive();
  } catch (e) {
    if (unmounted || seq !== loadSeq) return;
    error.value = `读取批次记录失败：${extractApiError(e)}`;
  }
}

async function fetchQuote() {
  if (quoting.value) return;
  error.value = "";
  notice.value = "";
  quoting.value = true;
  try {
    const { data } = await client.post(`${base.value}/quote`, {});
    if (unmounted) return;
    quote.value = data;
  } catch (e) {
    if (!unmounted) error.value = extractApiError(e);
  } finally {
    if (!unmounted) quoting.value = false;
  }
}

async function confirmBatch() {
  if (props.demo || !quote.value || confirming.value || !quote.value.can_confirm || !quote.value.affordable) return;
  error.value = "";
  notice.value = "";
  const qid = quote.value.quote_id;
  if (!pendingConfirm || pendingConfirm.quote_id !== qid) {
    const rid = crypto.randomUUID();
    pendingConfirm = {
      quote_id: qid,
      request_id: rid,
      payload: {
        request_id: rid,
        quote_id: quote.value.quote_id,
        input_hash: quote.value.input_hash,
        rule_version: quote.value.rule_version,
        rate_version: quote.value.rate_version,
        maximum_cny: quote.value.total_limit_cny,
      },
    };
  }
  const req = pendingConfirm;
  confirming.value = true;
  try {
    const { data } = await client.post(`${base.value}/confirm`, req.payload);
    if (unmounted) return;
    pendingConfirm = null;
    unresolvedNotice.value = "";
    quote.value = null;
    batches.value = [data, ...batches.value.filter((b) => b.id !== data.id)];
    notice.value = `已确认批次 ${data.id}（整组上限 ${fmtMoney(data.total_limit_cny)}，模拟账单），正在顺序执行 A/B/C。`;
    schedulePollIfActive();
  } catch (e: unknown) {
    if (unmounted) return;
    const status = (e as { response?: { status?: number } })?.response?.status;
    if (!status || status >= 500) {
      unresolvedNotice.value = "批次确认结果待确认（网络中断或超时），已保留原请求 ID，请先刷新核对批次列表或沿用原 ID 重试。";
    } else {
      pendingConfirm = null;
      error.value = extractApiError(e);
    }
  } finally {
    if (!unmounted) confirming.value = false;
  }
}

async function cancelActiveBatch() {
  if (!activeBatch.value || acting.value) return;
  error.value = "";
  acting.value = true;
  try {
    const { data } = await client.post(`${base.value}/cancel`, { batch_id: activeBatch.value.id });
    if (unmounted) return;
    batches.value = batches.value.map((b) => (b.id === data.id ? data : b));
    notice.value = `批次 ${data.id} 已请求取消，未开始动作已释放额度。`;
    schedulePollIfActive();
  } catch (e) {
    if (!unmounted) error.value = extractApiError(e);
  } finally {
    if (!unmounted) acting.value = false;
  }
}

async function resumeActiveBatch() {
  if (!activeBatch.value || acting.value) return;
  error.value = "";
  acting.value = true;
  try {
    const { data } = await client.post(`${base.value}/resume`, { batch_id: activeBatch.value.id });
    if (unmounted) return;
    batches.value = batches.value.map((b) => (b.id === data.id ? data : b));
    notice.value = `批次 ${data.id} 已续办（仅重试未完成动作，不重买成功项）。`;
    schedulePollIfActive();
  } catch (e) {
    if (!unmounted) error.value = extractApiError(e);
  } finally {
    if (!unmounted) acting.value = false;
  }
}

function assetUrl(assetId?: string): string {
  if (!assetId) return "";
  return buildAuthorizedAssetUrl(`/api/v1/web/assets/${encodeURIComponent(assetId)}`);
}

watch(
  () => [props.projectId, props.experimentId],
  () => {
    stopPoll();
    quote.value = null;
    batches.value = [];
    error.value = "";
    notice.value = "";
    unresolvedNotice.value = "";
    pendingConfirm = null;
    void loadBatches();
  },
  { immediate: true },
);

onBeforeUnmount(() => {
  unmounted = true;
  stopPoll();
});
</script>

<template>
  <section class="batch-panel" data-testid="exp-batch-panel">
    <div class="batch-head">
      <div>
        <h4>6b 批量报价与增量渲染</h4>
        <p class="muted small">
          6a 草案已免费创建（¥0.00）。下方为 <b>6b 模拟费率/模拟账单</b>，需独立确认整组上限后才顺序渲染 A/B/C，不自动更换工作台成片。
        </p>
      </div>
      <div class="batch-btns">
        <button class="outline" :disabled="quoting || confirming" data-testid="batch-quote-btn" @click="fetchQuote">
          {{ quoting ? "报价中…" : quote ? "刷新批量报价" : "查看三版批量报价" }}
        </button>
        <button class="outline" data-testid="batch-refresh-btn" @click="loadBatches">刷新进度</button>
      </div>
    </div>

    <p v-if="error" class="err" role="alert" data-testid="batch-error">{{ error }}</p>
    <p v-if="unresolvedNotice" class="warn" role="status" data-testid="batch-unresolved">{{ unresolvedNotice }}</p>
    <p v-if="notice" class="ok" role="status" data-testid="batch-notice">{{ notice }}</p>

    <div v-if="quote" class="quote-box" data-testid="batch-quote-box">
      <div class="quote-summary">
        <span class="tag sim">模拟报价</span>
        <span>规则 <code>{{ quote.rule_version }}</code> / 费率 <code>{{ quote.rate_version }}</code></span>
        <span>整组最高上限：<strong>{{ fmtMoney(quote.total_limit_cny) }}</strong></span>
        <span>共享去重节省：<strong>{{ fmtMoney(quote.shared_savings_cny) }}</strong></span>
        <span>历史已付 R：<strong>{{ fmtMoney(quote.history_paid_cny) }}</strong></span>
        <span v-if="quote.project_remaining_cny !== null">项目可用：{{ fmtMoney(quote.project_remaining_cny) }}</span>
        <span v-if="quote.workspace_remaining_cny !== null">工作区剩余：{{ fmtMoney(quote.workspace_remaining_cny) }}</span>
      </div>

      <p v-if="quote.unknowns.length" class="warn small">
        存在 {{ quote.unknowns.length }} 项历史成本回执未知（已知小计 {{ fmtMoney(quote.known_history_subtotal_cny) }}）。
      </p>
      <ul v-if="quote.blockers.length" class="err small">
        <li v-for="(b, idx) in quote.blockers" :key="idx">{{ b }}</li>
      </ul>

      <div class="table-wrap">
        <table class="mini-table">
          <thead>
            <tr>
              <th>变体</th>
              <th>新购视频</th>
              <th>新购生图</th>
              <th>新配音</th>
              <th>复用项数</th>
              <th>本版分摊上限</th>
              <th>音乐</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td><b>R 对照</b></td>
              <td>0</td>
              <td>0</td>
              <td>0</td>
              <td>原片</td>
              <td>¥0.00（历史 {{ fmtMoney(quote.control.history_paid_cny) }}）</td>
              <td>无</td>
            </tr>
            <tr v-for="lbl in ['A', 'B', 'C']" :key="lbl">
              <td><b>{{ lbl }}</b> · {{ quote.variants[lbl]?.title }}</td>
              <td>{{ quote.variants[lbl]?.new_video_count }}</td>
              <td>{{ quote.variants[lbl]?.new_image_count }}</td>
              <td>{{ quote.variants[lbl]?.new_voice_count }}</td>
              <td>{{ quote.variants[lbl]?.reused_items.length }}</td>
              <td>{{ fmtMoney(quote.variants[lbl]?.owned_limit_cny) }}</td>
              <td>{{ quote.variants[lbl]?.bgm ? quote.variants[lbl]?.bgm?.filename : "无" }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div class="batch-actions-bar">
        <button
          class="confirm"
          :disabled="demo || confirming || !quote.can_confirm || !quote.affordable"
          data-testid="batch-confirm-btn"
          @click="confirmBatch"
        >
          {{
            confirming
              ? "预留并启动中…"
              : pendingConfirm?.quote_id === quote.quote_id
                ? `用原请求 ID 核对/重试（上限 ${fmtMoney(quote.total_limit_cny)}）`
                : `确认本次批量渲染（上限 ${fmtMoney(quote.total_limit_cny)}，模拟额度）`
          }}
        </button>
      </div>
    </div>

    <div v-if="activeBatch" class="active-batch" data-testid="batch-active">
      <div class="batch-status-row">
        <strong>批次 <code>{{ activeBatch.id }}</code></strong>
        <span class="tag">{{ statusLabel[activeBatch.status] || activeBatch.status }}</span>
        <span class="tag sim">模拟账单</span>
        <span class="small">
          上限 {{ fmtMoney(activeBatch.total_limit_cny) }} =
          已结算 {{ fmtMoney(activeBatch.settled_cny) }} +
          待核实 {{ fmtMoney(activeBatch.unverified_cny) }} +
          已释放 {{ fmtMoney(activeBatch.released_cny) }} +
          冻结中 {{ fmtMoney(activeBatch.frozen_cny) }}
          <b v-if="activeBatch.conservation_ok" class="ok-inline">（守恒 ✓）</b>
        </span>
        <button
          v-if="activeBatch.status === 'queued' || activeBatch.status === 'running'"
          class="outline"
          :disabled="acting"
          data-testid="batch-cancel-btn"
          @click="cancelActiveBatch"
        >
          取消未开始动作
        </button>
        <button
          v-if="['partial_failed', 'failed', 'unverified', 'cancelled'].includes(activeBatch.status)"
          class="outline"
          :disabled="acting"
          data-testid="batch-resume-btn"
          @click="resumeActiveBatch"
        >
          续办/重试未完成动作
        </button>
      </div>

      <div class="variant-outputs">
        <article v-for="lbl in ['A', 'B', 'C']" :key="lbl" class="out-card" :data-testid="`batch-out-${lbl}`">
          <div class="out-head">
            <b>版本 {{ lbl }}</b>
            <span class="tag">{{ statusLabel[activeBatch.outcome.variants?.[lbl]?.status || 'queued'] || activeBatch.outcome.variants?.[lbl]?.status }}</span>
          </div>
          <p v-if="activeBatch.outcome.variants?.[lbl]?.error" class="err small">
            {{ activeBatch.outcome.variants?.[lbl]?.error }}
          </p>
          <template v-if="activeBatch.outcome.variants?.[lbl]?.asset_id">
            <video
              controls
              preload="metadata"
              class="preview-video"
              :src="assetUrl(activeBatch.outcome.variants?.[lbl]?.asset_id)"
            />
            <p class="small meta">
              资产 <code>{{ activeBatch.outcome.variants?.[lbl]?.asset_id }}</code> ·
              实测 {{ activeBatch.outcome.variants?.[lbl]?.measured_sec?.toFixed(2) }}s ·
              分支 r{{ activeBatch.outcome.variants?.[lbl]?.branch_revision }}
            </p>
            <p v-if="activeBatch.outcome.variants?.[lbl]?.bgm" class="small meta">
              BGM：{{ activeBatch.outcome.variants?.[lbl]?.bgm?.filename }}
              <span v-if="activeBatch.outcome.variants?.[lbl]?.pcm_vs_r">
                （PCM 差异 RMS {{ activeBatch.outcome.variants?.[lbl]?.pcm_vs_r?.rms_diff }}）
              </span>
            </p>
          </template>
        </article>
      </div>

      <div class="table-wrap">
        <table class="mini-table">
          <thead>
            <tr>
              <th>#</th>
              <th>动作</th>
              <th>归属</th>
              <th>使用方</th>
              <th>状态</th>
              <th>上限</th>
              <th>已结算</th>
              <th>待核实</th>
              <th>已释放</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="a in activeBatch.actions" :key="a.id">
              <td>{{ a.seq + 1 }}</td>
              <td>{{ kindLabel[a.kind] || a.kind }} · <code class="tiny">{{ a.target_node }}</code></td>
              <td>{{ a.owner_label }}</td>
              <td>{{ a.consumers.join(",") }}</td>
              <td>{{ stateLabel[a.state] || a.state }}</td>
              <td>{{ fmtMoney(a.limit_cny) }}</td>
              <td>{{ fmtMoney(a.settled_cny) }}</td>
              <td>{{ fmtMoney(a.unverified_cny) }}</td>
              <td>{{ fmtMoney(a.released_cny) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </section>
</template>

<style scoped>
.batch-panel {
  border-top: 1px solid #e2e8f0;
  padding-top: 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
}
.batch-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 10px;
  flex-wrap: wrap;
}
.batch-head h4 {
  margin: 0 0 4px;
  font-size: 14px;
}
.batch-head p {
  margin: 0;
}
.batch-btns,
.batch-actions-bar,
.batch-status-row {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  align-items: center;
}
.quote-box,
.active-batch {
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 10px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
}
.quote-summary {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
  align-items: center;
  font-size: 13px;
}
.table-wrap {
  width: 100%;
  overflow-x: auto;
}
.mini-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}
.mini-table th,
.mini-table td {
  border-bottom: 1px solid #e2e8f0;
  padding: 5px 6px;
  text-align: left;
  white-space: nowrap;
}
.variant-outputs {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 8px;
}
.out-card {
  background: #ffffff;
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  padding: 8px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}
.out-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.preview-video {
  width: 100%;
  max-height: 220px;
  border-radius: 6px;
  background: #0f172a;
}
.tiny {
  font-size: 11px;
}
.ok-inline {
  color: #15803d;
}
.muted {
  color: #475569;
  font-size: 12px;
}
.badge {
  display: inline-block;
  font-size: 11px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 999px;
  background: #e2e8f0;
  color: #0f172a;
}
.badge.sim {
  background: #fef3c7;
  color: #92400e;
  border: 1px solid #fcd34d;
}
.primary {
  background: #1d4ed8;
  color: #ffffff;
  border: 1px solid #1d4ed8;
  border-radius: 6px;
  padding: 7px 14px;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
}
.primary:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.outline {
  background: #ffffff;
  color: #0f172a;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  padding: 6px 12px;
  font-size: 13px;
  cursor: pointer;
}
.outline:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.err {
  color: #b91c1c;
  background: #fef2f2;
  border: 1px solid #fecaca;
  border-radius: 6px;
  padding: 8px 10px;
  font-size: 12px;
  margin: 0;
}
.warn {
  color: #92400e;
  background: #fffbeb;
  border: 1px solid #fde68a;
  border-radius: 6px;
  padding: 8px 10px;
  font-size: 12px;
  margin: 0;
}
.ok {
  color: #166534;
  background: #f0fdf4;
  border: 1px solid #bbf7d0;
  border-radius: 6px;
  padding: 8px 10px;
  font-size: 12px;
  margin: 0;
}
.batch-panel,
.quote-box,
.active-batch,
.variant-outputs,
.out-card {
  max-width: 100%;
  box-sizing: border-box;
}
.table-wrap {
  -webkit-overflow-scrolling: touch;
}
@media (max-width: 640px) {
  .variant-outputs {
    grid-template-columns: 1fr;
  }
  .batch-btns,
  .batch-actions-bar {
    width: 100%;
  }
  .primary,
  .outline {
    width: 100%;
  }
}
</style>
