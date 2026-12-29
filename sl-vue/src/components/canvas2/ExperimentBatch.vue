<script lang="ts">
interface PendingConfirmRecord {
  scopeKey: string;
  quote_id: string;
  request_id: string;
  payload: Record<string, unknown>;
  gen?: number;
}

// Module-scoped fallback surviving dialog close/reopen when sessionStorage is full or inaccessible (P1-10, R6 P2-02, R7 P1-10).
const pendingFallback = new Map<string, PendingConfirmRecord>();
const storageWriteFailed = new Set<string>();
// R7 P1-10: Tombstones for explicitly retired (abandoned/completed) request IDs + monotonic generation per scope.
const retiredRequestIds = new Map<string, Set<string>>();
// Multiple dialogs can retry the same UUID. A rejected request must not retire
// a concurrent confirmation that can still return a committed purchase.
const inFlightConfirms = new Map<string, number>();
const pendingGenCounter = new Map<string, number>();

function nextPendingGen(scope: string): number {
  const n = (pendingGenCounter.get(scope) || 0) + 1;
  pendingGenCounter.set(scope, n);
  return n;
}

function isRetired(scope: string, requestId: string): boolean {
  return retiredRequestIds.get(scope)?.has(requestId) === true;
}

function retireRequest(scope: string, requestId: string): void {
  let set = retiredRequestIds.get(scope);
  if (!set) {
    set = new Set<string>();
    retiredRequestIds.set(scope, set);
  }
  set.add(requestId);
}

// Cross-instance terminal notifications so an unmounted dialog's late success disarms reopened dialogs (R6 P1-11).
type BatchResolvedListener = (req: PendingConfirmRecord, data: unknown, via: "list" | "post") => void;
const resolvedListeners = new Set<BatchResolvedListener>();
type BatchRejectedListener = (scope: string, qid: string, rid: string, reason: string) => void;
const rejectedListeners = new Set<BatchRejectedListener>();
</script>

<script setup lang="ts">
import { tx, txServer } from "@/i18n";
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
    bgm?: Record<string, unknown> | null;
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
  execution_status?: string;
  needs_reconciliation?: boolean;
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
    cancel_requested?: boolean;
    additional_risk_cny?: number;
    unattributed_actions?: string[];
    variants?: Record<
      string,
      {
        status: string;
        asset_id?: string;
        deliverable?: boolean;
        delivery_error?: string | null;
        delivery_checked_at?: string;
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
  updated_at?: string | null;
}

const props = defineProps<{
  projectId: string;
  experimentId: string;
  demo?: boolean;
  workspaceId?: string;
  userId?: string;
}>();

const base = computed(
  () =>
    `/api/v1/web/projects/${encodeURIComponent(props.projectId)}/experiments/${encodeURIComponent(props.experimentId)}`,
);

function currentScopeKey(): string {
  return `${props.workspaceId || "default"}|${props.userId || "anon"}|${props.projectId}|${props.experimentId}`;
}

function storageKey(scope: string): string {
  return `exp6b_pending:${scope}`;
}

// Authoritative cross-instance rule (R3 P1-08 + R4 P1-09 + R5 P1-10):
// - If sessionStorage has a valid record for `scope`, it ALWAYS wins (an unmounted R1 instance can never
//   overwrite or delete a newer R2 written by another instance).
// - If sessionStorage is readable but the last write to `scope` threw QuotaExceededError, or if
//   sessionStorage is disabled/inaccessible, consult the MODULE-SCOPED fallback so request_id survives
//   dialog unmount/remount!

// R7 P1-10: Retired tombstones & monotonic generation ensure abandoned R1 in recovered sessionStorage
// can NEVER overwrite a newer in-memory R2!
function readPending(scope: string): PendingConfirmRecord | null {
  const mem = pendingFallback.get(scope) || null;
  const memValid = mem && !isRetired(scope, mem.request_id) ? mem : null;
  try {
    if (typeof sessionStorage !== "undefined") {
      const raw = sessionStorage.getItem(storageKey(scope));
      if (raw) {
        const parsed = JSON.parse(raw) as PendingConfirmRecord;
        if (parsed && parsed.scopeKey === scope && parsed.request_id && parsed.quote_id && parsed.payload) {
          if (isRetired(scope, parsed.request_id)) {
            // Storage became readable again with an explicitly retired R1 — clean it out & prefer newer R2!
            try {
              if (memValid) {
                sessionStorage.setItem(storageKey(scope), JSON.stringify(memValid));
              } else {
                sessionStorage.removeItem(storageKey(scope));
              }
              storageWriteFailed.delete(scope);
            } catch {
              // Keep tombstone winning if storage still rejects writes.
            }
            return memValid;
          }
          if (memValid && memValid.request_id !== parsed.request_id && (memValid.gen || 0) > (parsed.gen || 0)) {
            try {
              sessionStorage.setItem(storageKey(scope), JSON.stringify(memValid));
              storageWriteFailed.delete(scope);
            } catch {
              // Keep newer in-memory R2.
            }
            return memValid;
          }
          storageWriteFailed.delete(scope);
          const merged = parsed.gen ? parsed : { ...parsed, gen: memValid?.request_id === parsed.request_id ? memValid.gen : nextPendingGen(scope) };
          pendingFallback.set(scope, merged);
          return merged;
        }
        return memValid;
      }
      if (storageWriteFailed.has(scope) || memValid) {
        return memValid;
      }
      return null;
    }
  } catch {
    // Fall back to in-memory map if sessionStorage throws/is inaccessible (including SecurityError transitions!).
  }
  return memValid;
}

function writePending(rec: PendingConfirmRecord): void {
  const stamped: PendingConfirmRecord = { ...rec, gen: rec.gen ?? nextPendingGen(rec.scopeKey) };
  // R6 P2-02 & R7 P1-10: Always keep the in-memory copy for the page session until explicitly cleared/retired!
  pendingFallback.set(stamped.scopeKey, stamped);
  try {
    if (typeof sessionStorage !== "undefined") {
      sessionStorage.setItem(storageKey(stamped.scopeKey), JSON.stringify(stamped));
      storageWriteFailed.delete(stamped.scopeKey);
      return;
    }
  } catch {
    // QuotaExceededError or disabled storage: mark write failure for this scope!
    storageWriteFailed.add(stamped.scopeKey);
    return;
  }
  storageWriteFailed.add(stamped.scopeKey);
}

function clearPending(scope: string): void {
  const existing = pendingFallback.get(scope);
  if (existing) retireRequest(scope, existing.request_id);
  pendingFallback.delete(scope);
  storageWriteFailed.delete(scope);
  try {
    if (typeof sessionStorage !== "undefined") {
      const raw = sessionStorage.getItem(storageKey(scope));
      if (raw) {
        const parsed = JSON.parse(raw) as PendingConfirmRecord;
        if (parsed?.request_id) retireRequest(scope, parsed.request_id);
      }
      sessionStorage.removeItem(storageKey(scope));
    }
  } catch {
    // Ignore storage errors; tombstone remains active in memory for this page session!
  }
}

function clearPendingIfMatches(scope: string, quoteId: string, requestId: string): boolean {
  // R8 P2-04: Read current pending BEFORE retiring so an exact 409/resolved match actually clears
  // memory + storage + UI retry prompt! Always tombstone `requestId` afterwards so stale storage
  // can never resurrect it.
  const cur = readPending(scope);
  const matched = Boolean(cur && cur.scopeKey === scope && cur.quote_id === quoteId && cur.request_id === requestId);
  retireRequest(scope, requestId);
  if (!matched) return false;
  clearPending(scope);
  return true;
}

const quote = ref<BatchQuoteData | null>(null);
const batches = ref<BatchData[]>([]);
const selectedBatchId = ref("");
function isExecuting(b: BatchData): boolean {
  return b.status === "queued" || b.status === "running";
}
// Creation order differs from execution order after a remote resume. Keep
// cancel visible for the live batch and retain its details once it finishes.
const runningBatch = computed(() => batches.value.find(isExecuting));
const activeBatch = computed(() => runningBatch.value
  ?? batches.value.find(b => b.id === selectedBatchId.value)
  ?? batches.value[0] ?? null);
const reviewCompleted = computed(() => {
  const b = activeBatch.value;
  if (!b || !["completed", "delivery_unavailable"].includes(b.status)) return false;
  // Older servers project the archived dispute on the action only.
  return b.needs_reconciliation || b.actions.some(a =>
    a.state === "unknown" || a.receipt?.history_billing_conflict === true);
});
const historyConflicts = computed(() => batches.value.flatMap(batch =>
  (batch.actions || []).filter(a => a.receipt?.history_billing_conflict === true)
    .map(action => ({ batchId: batch.id, action })),
));
const quoting = ref(false);
const confirming = ref(false);
const acting = ref(false);
const error = ref("");
const listError = ref("");
const notice = ref("");
// A verified request remains verified through execution and settlement.
// Status/amount notices, on the other hand, belong to one snapshot.
let acknowledgedBatchId = "";
function clearNotice() {
  acknowledgedBatchId = "";
  notice.value = "";
}
const unresolvedNotice = ref("");
const hasPendingConfirm = ref(false);
const pendingQuoteId = ref<string | null>(null);
let pollTimer: ReturnType<typeof setTimeout> | null = null;
let pollFailures = 0;
let cancelTracking: { batchId: string; releasedCents: number; token: number; final: boolean } | null = null;
let pendingRequestId: string | null = null;
let unmounted = false;
let scopeEpoch = 0;
let loadSeq = 0;
let acceptedListSeq = 0;
let quoteSeq = 0;
let confirmSeq = 0;
let batchActionSeq = 0;
let confirmedSeqFloor = 0;

function isCurrent(scope: string, epoch: number): boolean {
  return !unmounted && epoch === scopeEpoch && scope === currentScopeKey();
}

function syncPendingNotice(scope: string): void {
  const pending = readPending(scope);
  pendingRequestId = pending?.request_id ?? null;
  hasPendingConfirm.value = Boolean(pending);
  pendingQuoteId.value = pending ? pending.quote_id : null;
  if (pending) {
    unresolvedNotice.value = tx("存在待核对的确认请求（ID: {0}…），已保留原请求体与 ID，请先刷新核对批次列表或沿用原 ID 重试。", [pending.request_id.slice(0, 8)]);
  } else {
    unresolvedNotice.value = "";
  }
}

function resetPendingConfirm(): void {
  const scope = currentScopeKey();
  if (confirming.value) return;
  clearPending(scope);
  pendingRequestId = null;
  hasPendingConfirm.value = false;
  pendingQuoteId.value = null;
  unresolvedNotice.value = "";
  notice.value = tx("已放弃待确认记录，可重新获取报价并发起新批次。");
}

const statusLabel: Record<string, string> = {
  queued: tx("排队中"),
  running: tx("执行中"),
  completed: tx("已完成"),
  partial_failed: tx("部分失败"),
  failed: tx("失败"),
  cancelled: tx("已取消"),
  unverified: tx("待核实"),
  expired: tx("已过期"),
  delivery_unavailable: tx("成片暂不可用"),
};

const kindLabel: Record<string, string> = {
  image: tx("生图"),
  review: tx("评审"),
  video: tx("视频"),
  voice: tx("配音(干声)"),
  captions: tx("字幕"),
  bgm: tx("音乐校验"),
  mix: tx("混音"),
  post: tx("最终合成"),
};

const stateLabel: Record<string, string> = {
  ready: tx("待执行"),
  submitting: tx("提交中"),
  submitted: tx("已提交"),
  done: tx("已完成"),
  failed: tx("失败"),
  cancelled: tx("已取消"),
  unknown: tx("待核实"),
  released: tx("已释放"),
};

function fmtMoney(v: number | null | undefined): string {
  if (v === null || v === undefined) return tx("未知");
  return `¥${Number(v).toFixed(2)}`;
}

function musicLabel(bgm: Record<string, unknown> | null | undefined): string {
  if (bgm === null) return tx("无");
  if (typeof bgm?.filename !== "string" || !bgm.filename) return tx("未知");
  const ratio = bgm.volume_ratio;
  if (typeof ratio !== "number" || !Number.isFinite(ratio)) return bgm.filename;
  return `${bgm.filename} · ${Math.round(ratio * 1000) / 10}%`;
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
  if (runningBatch.value) {
    const scope = currentScopeKey();
    const epoch = scopeEpoch;
    pollTimer = setTimeout(() => {
      if (isCurrent(scope, epoch)) void loadBatches();
    }, 1000 * 2 ** pollFailures);
  }
}

// R7 P2-03 & R8 P2-02/P2-03: Generation-aware monotonic batch merge.
// - Higher execution generation (`outcome.lease.token`) ALWAYS wins (allows legitimate remote resume
//   to replace an older `partial_failed` / `failed` / `cancelled` snapshot!).
// - Within the same generation, a late `queued`/`running` response NEVER regresses an observed terminal state,
//   and a lower `outcome.sequence` never overwrites a higher one.
const TERMINAL_BATCH_STATUSES = new Set(["completed", "partial_failed", "failed", "cancelled", "unverified", "expired", "delivery_unavailable"]);

function updateCancellationNotice() {
  const b = activeBatch.value;
  if (!cancelTracking) return;
  const higherToken = b && batchLeaseToken(b) > cancelTracking.token;
  // Revocation can advance the token once when the original cancel completes.
  // A later lease must never inherit the released amount from that cancel.
  if (!b || b.id !== cancelTracking.batchId ||
      (higherToken && (cancelTracking.final || isExecuting(b) || !b.outcome.cancel_requested))) {
    cancelTracking = null;
    clearNotice();
    return;
  }
  if (!TERMINAL_BATCH_STATUSES.has(b.status)) {
    notice.value = b.outcome.cancel_requested
      ? tx("批次 {0} 已记录取消请求，当前动作结束后核算额度。", [b.id])
      : tx("批次 {0} 仍在执行，尚未确认取消。", [b.id]);
    return;
  }
  const delta = Math.round(b.released_cny * 100) - cancelTracking.releasedCents;
  const amount = delta > 0 ? tx("新增释放 {0}", [fmtMoney(delta / 100)]) : tx("已释放额度未增加");
  notice.value = tx("批次 {0} {1}，{2}。", [b.id, statusLabel[b.status] || b.status, amount]);
  cancelTracking.token = batchLeaseToken(b);
  cancelTracking.final = true;
}

function batchSeq(b: BatchData): number {
  return Number((b.outcome as { sequence?: number } | undefined)?.sequence ?? 0);
}
function batchLeaseToken(b: BatchData): number {
  return Number((b.outcome as { lease?: { token?: number } } | undefined)?.lease?.token ?? 0);
}
function timestampMicros(value?: string | null): number {
  if (!value) return 0;
  // SQL timestamps can differ within a millisecond. Date.parse truncates
  // the final three fractional digits, so keep those for same-lease updates.
  const time = Date.parse(value);
  const fraction = value.match(/\.(\d+)/)?.[1] ?? "";
  return Number.isFinite(time) ? time * 1000 + Number(fraction.padEnd(6, "0").slice(3, 6)) : 0;
}

function selectLedger(existing: BatchData, incoming: BatchData, atStart: BatchData | undefined, superseded: boolean): BatchData {
  const exTok = batchLeaseToken(existing);
  const inTok = batchLeaseToken(incoming);
  const exTerm = TERMINAL_BATCH_STATUSES.has(existing.status);
  const inTerm = TERMINAL_BATCH_STATUSES.has(incoming.status);
  // A higher execution generation replaces an older terminal snapshot (e.g. remote resume token 2 -> 3),
  // while guarding terminal snapshots lacking a lease token against a stale token-1 running replay!
  if (inTok > exTok && (exTok > 0 || !exTerm || inTok >= 2)) return incoming;
  if (inTok < exTok && (inTok > 0 || !inTerm)) return existing;
  const exSeq = batchSeq(existing);
  const inSeq = batchSeq(incoming);
  if (exTerm && !inTerm) return existing;
  if (inSeq < exSeq) return existing;
  // Reconciliation can change accounting without scheduling a worker.
  if (exTok === inTok && exSeq === inSeq) {
    const delta = timestampMicros(incoming.updated_at) - timestampMicros(existing.updated_at);
    if (delta < 0) return existing;
    if (delta === 0 && superseded && (!inTerm || exTerm)) return existing;
    // Legacy/SQLite rows can have no timestamp, or the same second. A reply
    // identical to the balance at request start must not undo a release
    // observed in the meantime (GET and POST can arrive in either order).
    if (delta === 0 && atStart && atStart !== existing && exTerm && inTerm &&
        atStart.unverified_cny === incoming.unverified_cny &&
        atStart.released_cny === incoming.released_cny &&
        (existing.unverified_cny !== incoming.unverified_cny ||
         existing.released_cny !== incoming.released_cny)) return existing;
  }
  return incoming;
}

// Ledger changes and file checks are independent. Take only delivery fields
// from a newer observation of the exact same final, never its money or lease.
function mergeBatchSnapshot(
  existing: BatchData | undefined, incoming: BatchData, atStart?: BatchData,
  source: "action" | "list" | "superseded" = "action",
): BatchData {
  if (!existing || existing.id !== incoming.id) return incoming;
  const ledger = selectLedger(existing, incoming, atStart, source === "superseded");
  const variants = { ...ledger.outcome.variants };
  let changed = false;
  for (const [label, variant] of Object.entries(variants)) {
    const before = existing.outcome.variants?.[label];
    const next = incoming.outcome.variants?.[label];
    if (!before?.asset_id || !next || before.asset_id !== next.asset_id || before.sha256 !== next.sha256 ||
        ![before, next].every(v => ["completed", "delivery_unavailable"].includes(v.status))) continue;
    const delta = timestampMicros(next.delivery_checked_at) - timestampMicros(before.delivery_checked_at);
    // For a legacy response with no observation timestamp, an overlapping
    // action cannot undo the GET that arrived while the request was pending.
    const preferNext = delta !== 0 ? delta > 0 :
      source === "list" || (source === "action" && (!atStart || atStart === existing));
    const check = preferNext ? next : before;
    if (variant === check) continue;
    variants[label] = {
      ...variant, status: check.status, deliverable: check.deliverable,
      delivery_error: check.delivery_error, delivery_checked_at: check.delivery_checked_at,
    };
    changed = true;
  }
  if (!changed) return ledger;
  const execution = ledger.execution_status ?? (ledger.status === "delivery_unavailable" ? "completed" : ledger.status);
  const unavailable = Object.values(variants).some(v => v.status === "delivery_unavailable" ||
    (v.status === "completed" && v.deliverable === false));
  return {
    ...ledger,
    status: execution === "completed" && unavailable ? "delivery_unavailable" : execution,
    outcome: { ...ledger.outcome, variants },
  };
}

// Whichever response first proves acceptance consumes this exact request once.
// The original POST may still be pending in another instance of the dialog.
function acknowledge(req: PendingConfirmRecord, data: BatchData, via: "list" | "post") {
  if (!clearPendingIfMatches(req.scopeKey, req.quote_id, req.request_id)) return;
  for (const listener of resolvedListeners) listener(req, data, via);
}

async function loadBatches() {
  stopPoll();
  const scope = currentScopeKey();
  const epoch = scopeEpoch;
  const seq = ++loadSeq;
  const atStart = new Map(batches.value.map(b => [b.id, b]));
  try {
    const { data } = await client.get(`${base.value}/batches`);
    if (!isCurrent(scope, epoch)) return;
    const incoming: BatchData[] = data.batches || [];
    // Request order only decides list membership. A GET may read the DB
    // after a later POST, and a subsequent failed GET is not a snapshot.
    const superseded = seq <= confirmedSeqFloor || seq < acceptedListSeq;
    if (seq === loadSeq && !superseded) {
      listError.value = "";
      pollFailures = 0;
    }
    const existingMap = new Map(batches.value.map((b) => [b.id, b]));
    const previous = activeBatch.value;
    if (superseded) {
      const byId = new Map(incoming.map(b => [b.id, b]));
      batches.value = batches.value.map(b => {
        const row = byId.get(b.id);
        return row ? mergeBatchSnapshot(b, row, atStart.get(b.id), "superseded") : b;
      });
    } else {
      acceptedListSeq = seq;
      batches.value = incoming.map(b => mergeBatchSnapshot(existingMap.get(b.id), b, atStart.get(b.id), "list"));
    }
    if (runningBatch.value) selectedBatchId.value = runningBatch.value.id;
    const current = activeBatch.value;
    if (previous && (previous.id !== current?.id || (previous.id !== acknowledgedBatchId &&
        (previous.status !== current.status || batchLeaseToken(previous) !== batchLeaseToken(current))))) {
      clearNotice();
    }
    const pending = readPending(scope);
    const matched = pending && batches.value.find(
      b => b.request_id === pending.request_id && b.quote_id === pending.quote_id,
    );
    if (pending && matched) {
      acknowledge(pending, matched, "list");
    } else {
      syncPendingNotice(scope);
    }
    updateCancellationNotice();
    schedulePollIfActive();
  } catch (e) {
    if (!isCurrent(scope, epoch) || seq <= confirmedSeqFloor || seq !== loadSeq) return;
    listError.value = tx("读取批次记录失败，{0}", [extractApiError(e)]);
    syncPendingNotice(scope);
    const status = (e as { response?: { status?: number } })?.response?.status;
    if (!status || status === 408 || status === 429 || status >= 500) {
      pollFailures = Math.min(pollFailures + 1, 4);
      schedulePollIfActive();
    }
  }
}

async function fetchQuote() {
  const scope = currentScopeKey();
  const epoch = scopeEpoch;
  const seq = ++quoteSeq;
  if (confirming.value && isCurrent(scope, epoch)) return;
  cancelTracking = null;
  error.value = "";
  clearNotice();
  quoting.value = true;
  try {
    const { data } = await client.post(`${base.value}/quote`, {});
    if (!isCurrent(scope, epoch) || seq !== quoteSeq) return;
    if (data?.experiment_id && data.experiment_id !== props.experimentId) return;
    quote.value = data;
    syncPendingNotice(scope);
  } catch (e) {
    if (isCurrent(scope, epoch) && seq === quoteSeq) error.value = extractApiError(e);
  } finally {
    if (isCurrent(scope, epoch) && seq === quoteSeq) quoting.value = false;
  }
}

async function confirmBatch() {
  const scope = currentScopeKey();
  const epoch = scopeEpoch;
  if (props.demo || !quote.value || confirming.value || acting.value || !quote.value.can_confirm || !quote.value.affordable) return;
  error.value = "";
  clearNotice();
  const qid = quote.value.quote_id;
  let pending = readPending(scope);
  // R6 P1-11: Never silently mint a new UUID if the UI was showing "用原请求 ID 核对/重试"
  // for this exact quote (e.g. an older unmounted dialog just resolved and cleared the pending record)!
  if ((!pending || pending.quote_id !== qid) && hasPendingConfirm.value && pendingQuoteId.value === qid) {
    hasPendingConfirm.value = false;
    pendingQuoteId.value = null;
    unresolvedNotice.value = "";
    quote.value = null;
    quoteSeq += 1;
    quoting.value = false;
    await loadBatches();
    if (!activeBatch.value) {
      notice.value = tx("原待核对请求状态已变化，已刷新批次列表；如需发起新渲染，请重新获取报价。");
    }
    return;
  }
  if (pending && pending.quote_id !== qid) {
    syncPendingNotice(scope);
    error.value = tx("另一份报价的确认结果尚未核实，请先核对原请求。");
    return;
  }
  if (!pending) {
    const rid = crypto.randomUUID();
    pending = {
      scopeKey: scope,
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
    writePending(pending);
    hasPendingConfirm.value = true;
    pendingQuoteId.value = pending.quote_id;
  }
  const req = pending;
  pendingRequestId = req.request_id;
  // P2-04: Separate confirmSeq from batchActionSeq so cancel/resume never cancels confirm's completion/finally!
  const seq = ++confirmSeq;
  confirming.value = true;
  const key = JSON.stringify([scope, req.request_id]);
  inFlightConfirms.set(key, (inFlightConfirms.get(key) ?? 0) + 1);
  try {
    const { data } = await client.post(`${base.value}/confirm`, req.payload);
    acknowledge(req, data, "post");
  } catch (e: unknown) {
    if (isRetired(scope, req.request_id)) return;
    const status = (e as { response?: { status?: number } })?.response?.status;
    // An unavailable endpoint (including the disabled-render 404), proxy
    // timeout or throttling cannot tell us whether the original POST committed.
    const rejected = status && [400, 402, 409, 422].includes(status) && inFlightConfirms.get(key) === 1;
    if (rejected && clearPendingIfMatches(scope, req.quote_id, req.request_id)) {
      for (const listener of rejectedListeners) {
        listener(scope, req.quote_id, req.request_id, extractApiError(e));
      }
    } else if (isCurrent(scope, epoch) && seq === confirmSeq) {
      syncPendingNotice(scope);
    }
  } finally {
    const remaining = (inFlightConfirms.get(key) ?? 1) - 1;
    if (remaining > 0) inFlightConfirms.set(key, remaining);
    else inFlightConfirms.delete(key);
    if (isCurrent(scope, epoch) && seq === confirmSeq) confirming.value = false;
  }
}

async function cancelActiveBatch() {
  const scope = currentScopeKey();
  const epoch = scopeEpoch;
  if (!activeBatch.value || acting.value || confirming.value) return;
  const seq = ++batchActionSeq;
  const loadAtStart = loadSeq;
  const target = activeBatch.value;
  const batchId = target.id;
  const releasedCents = Math.round(target.released_cny * 100);
  cancelTracking = null;
  clearNotice();
  error.value = "";
  acting.value = true;
  try {
    // Allow the server's 30s dispatch-lock wait to return its actual result.
    const { data } = await client.post(`${base.value}/cancel`, { batch_id: batchId }, { timeout: 35_000 });
    if (!isCurrent(scope, epoch) || seq !== batchActionSeq) return;
    confirmedSeqFloor = Math.max(confirmedSeqFloor, loadAtStart);
    const prev = batches.value.find((b) => b.id === data.id);
    const merged = mergeBatchSnapshot(prev, data as BatchData, target);
    batches.value = batches.value.map((b) => (b.id === data.id ? merged : b));
    if (merged === prev) {
      notice.value = tx("批次 {0} 当前{1}，已忽略迟到取消回包。", [merged.id, statusLabel[merged.status] || merged.status]);
    } else {
      cancelTracking = { batchId, releasedCents, token: batchLeaseToken(merged), final: false };
      updateCancellationNotice();
    }
    schedulePollIfActive();
  } catch (e) {
    if (isCurrent(scope, epoch) && seq === batchActionSeq) error.value = extractApiError(e);
  } finally {
    if (isCurrent(scope, epoch) && seq === batchActionSeq) acting.value = false;
  }
}

async function resumeActiveBatch() {
  const scope = currentScopeKey();
  const epoch = scopeEpoch;
  if (!activeBatch.value || acting.value || confirming.value) return;
  const seq = ++batchActionSeq;
  const loadAtStart = loadSeq;
  const target = activeBatch.value;
  cancelTracking = null;
  clearNotice();
  error.value = "";
  acting.value = true;
  try {
    const { data } = await client.post(`${base.value}/resume`, { batch_id: target.id });
    if (!isCurrent(scope, epoch) || seq !== batchActionSeq) return;
    confirmedSeqFloor = Math.max(confirmedSeqFloor, loadAtStart);
    const prev = batches.value.find((b) => b.id === data.id);
    const merged = mergeBatchSnapshot(prev, data as BatchData, target);
    batches.value = batches.value.map((b) => (b.id === data.id ? merged : b));
    if (merged.id === activeBatch.value?.id) {
      const status = statusLabel[merged.status] ?? merged.status;
      notice.value = isExecuting(merged) && batchLeaseToken(merged) > batchLeaseToken(target)
        ? tx("批次 {0} 已续办，当前{1}。", [merged.id, status])
        : tx("批次 {0} 已核对，当前{1}。", [merged.id, status]);
    }
    schedulePollIfActive();
  } catch (e) {
    if (!isCurrent(scope, epoch) || seq !== batchActionSeq) return;
    error.value = extractApiError(e);
    // Phase one can commit a refund or release even when phase two refuses
    // a new hold. Re-read the ledger without masking the action error.
    await loadBatches();
  } finally {
    if (isCurrent(scope, epoch) && seq === batchActionSeq) acting.value = false;
  }
}

function selectBatch(event: Event) {
  selectedBatchId.value = (event.target as HTMLSelectElement).value;
  cancelTracking = null;
  clearNotice();
}

function assetUrl(assetId?: string): string {
  if (!assetId) return "";
  return buildAuthorizedAssetUrl(`/api/v1/web/assets/${encodeURIComponent(assetId)}`);
}

watch(
  () => [props.workspaceId || "default", props.userId || "anon", props.projectId, props.experimentId],
  () => {
    scopeEpoch += 1;
    quoteSeq += 1;
    confirmSeq += 1;
    batchActionSeq += 1;
    confirmedSeqFloor = 0;
    acceptedListSeq = 0;
    stopPoll();
    quoting.value = false;
    confirming.value = false;
    acting.value = false;
    quote.value = null;
    batches.value = [];
    selectedBatchId.value = "";
    cancelTracking = null;
    listError.value = "";
    pollFailures = 0;
    error.value = "";
    clearNotice();
    syncPendingNotice(currentScopeKey());
    void loadBatches();
  },
  { immediate: true },
);

const onResolved: BatchResolvedListener = (req, rawData, via) => {
  if (unmounted || req.scopeKey !== currentScopeKey() ||
      pendingRequestId !== req.request_id || pendingQuoteId.value !== req.quote_id) return;
  // A GET acknowledgement is authoritative even with a POST still awaiting its reply.
  confirmSeq += 1;
  confirming.value = false;
  pendingRequestId = null;
  hasPendingConfirm.value = false;
  pendingQuoteId.value = null;
  unresolvedNotice.value = "";
  quote.value = null;
  quoteSeq += 1;
  quoting.value = false;
  confirmedSeqFloor = ++loadSeq;
  cancelTracking = null;
  const data = rawData as BatchData;
  selectedBatchId.value = via === "post" ? data.id : "";
  error.value = "";
  const prev = batches.value.find(b => b.id === data.id);
  const merged = mergeBatchSnapshot(prev, data);
  if (via === "list" && prev) {
    // Keep the server's list order if a newer batch is already present.
    batches.value = batches.value.map(b => b.id === data.id ? merged : b);
  } else {
    batches.value = [merged, ...batches.value.filter(b => b.id !== data.id)];
  }
  clearNotice();
  if (activeBatch.value?.id === merged.id) {
    if (via === "list") {
      acknowledgedBatchId = merged.id;
      notice.value = tx("已核对批次 {0}，不再重复提交。", [merged.id]);
    } else {
      notice.value = tx("已确认批次 {0}（整组上限 {1}，模拟账单），{2}。", [merged.id, fmtMoney(merged.total_limit_cny), statusLabel[merged.status] || merged.status]);
    }
  }
  schedulePollIfActive();
};
const onRejected: BatchRejectedListener = (scope, qid, rid, reason) => {
  if (unmounted || scope !== currentScopeKey() || pendingRequestId !== rid || pendingQuoteId.value !== qid) return;
  const newer = readPending(scope);
  if (newer && newer.request_id !== rid) return;
  confirmSeq += 1;
  confirming.value = false;
  syncPendingNotice(scope);
  if (quote.value && quote.value.quote_id !== qid) return;
  quote.value = null;
  quoteSeq += 1;
  quoting.value = false;
  error.value = reason + tx("，请重新报价。");
};
rejectedListeners.add(onRejected);
resolvedListeners.add(onResolved);

onBeforeUnmount(() => {
  unmounted = true;
  resolvedListeners.delete(onResolved);
  rejectedListeners.delete(onRejected);
  stopPoll();
});
</script>

<template>
  <section class="batch-panel" data-testid="exp-batch-panel">
    <div class="batch-head">
      <div>
        <h4>{{ tx("6b 批量报价与增量渲染") }}</h4>
        <p class="muted small">
          {{ tx("6a 草案已免费创建（¥0.00）。下方为") }} <b>{{ tx("6b 模拟费率/模拟账单") }}</b>{{ tx("，需独立确认整组上限后才顺序渲染 A/B/C，不自动更换工作台成片。") }}
        </p>
      </div>
      <div class="batch-btns">
        <button class="outline" :disabled="quoting || confirming" data-testid="batch-quote-btn" @click="fetchQuote">
          {{ quoting ? tx("报价中…") : quote ? tx("刷新批量报价") : tx("查看三版批量报价") }}
        </button>
        <button class="outline" data-testid="batch-refresh-btn" @click="loadBatches">{{ tx("刷新进度") }}</button>
      </div>
    </div>

    <p v-if="error || listError" class="err" role="alert" data-testid="batch-error">
      {{ [error, listError].filter(Boolean).join(" · ") }}
    </p>
    <div v-if="unresolvedNotice" class="warn" role="status" data-testid="batch-unresolved">
      <span>{{ unresolvedNotice }}</span>
      <button
        v-if="hasPendingConfirm"
        type="button"
        class="outline tiny-btn"
        data-testid="batch-reset-pending-btn"
        :disabled="confirming"
        @click="resetPendingConfirm"
      >
        {{ tx("放弃待确认并新建") }}
      </button>
    </div>
    <p v-if="notice" class="ok" role="status" data-testid="batch-notice">{{ notice }}</p>

    <div v-if="quote" class="quote-box" data-testid="batch-quote-box">
      <div class="quote-summary">
        <span class="tag sim">{{ tx("模拟报价") }}</span>
        <span>{{ tx("规则") }} <code>{{ quote.rule_version }}</code> {{ tx("/ 费率") }} <code>{{ quote.rate_version }}</code></span>
        <span>{{ tx("整组最高上限：") }}<strong>{{ fmtMoney(quote.total_limit_cny) }}</strong></span>
        <span>{{ tx("共享去重节省：") }}<strong>{{ fmtMoney(quote.shared_savings_cny) }}</strong></span>
        <span>{{ tx("历史已付 R：") }}<strong>{{ fmtMoney(quote.history_paid_cny) }}</strong></span>
        <span v-if="quote.project_remaining_cny !== null">{{ tx("项目可用：{0}", [fmtMoney(quote.project_remaining_cny)]) }}</span>
        <span v-if="quote.workspace_remaining_cny !== null">{{ tx("工作区剩余：{0}", [fmtMoney(quote.workspace_remaining_cny)]) }}</span>
      </div>

      <p v-if="quote.unknowns.length" class="warn small">
        {{ tx("存在 {0} 项历史成本回执未知（已知小计 {1}）。", [quote.unknowns.length, fmtMoney(quote.known_history_subtotal_cny)]) }}
      </p>
      <ul v-if="quote.blockers.length" class="err small">
        <li v-for="(b, idx) in quote.blockers" :key="idx">{{ txServer(b) }}</li>
      </ul>

      <div class="table-wrap">
        <table class="mini-table">
          <thead>
            <tr>
              <th>{{ tx("变体") }}</th>
              <th>{{ tx("新购视频") }}</th>
              <th>{{ tx("新购生图") }}</th>
              <th>{{ tx("新配音") }}</th>
              <th>{{ tx("复用项数") }}</th>
              <th>{{ tx("本版分摊上限") }}</th>
              <th>{{ tx("音乐") }}</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td><b>{{ tx("R 对照") }}</b></td>
              <td>0</td>
              <td>0</td>
              <td>0</td>
              <td>{{ tx("原片") }}</td>
              <td>{{ tx("¥0.00（历史 {0}）", [fmtMoney(quote.control.history_paid_cny)]) }}</td>
              <td>{{ musicLabel(quote.control.bgm) }}</td>
            </tr>
            <tr v-for="lbl in ['A', 'B', 'C']" :key="lbl">
              <td><b>{{ lbl }}</b> · {{ txServer(quote.variants[lbl]?.title ?? "") }}</td>
              <td>{{ quote.variants[lbl]?.new_video_count }}</td>
              <td>{{ quote.variants[lbl]?.new_image_count }}</td>
              <td>{{ quote.variants[lbl]?.new_voice_count }}</td>
              <td>{{ quote.variants[lbl]?.reused_items.length }}</td>
              <td>{{ fmtMoney(quote.variants[lbl]?.owned_limit_cny) }}</td>
              <td>{{ musicLabel(quote.variants[lbl]?.bgm) }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div class="batch-actions-bar">
        <button
          class="confirm"
          :disabled="demo || confirming || acting || !quote.can_confirm || !quote.affordable ||
            (hasPendingConfirm && pendingQuoteId !== quote.quote_id)"
          data-testid="batch-confirm-btn"
          @click="confirmBatch"
        >
          {{
            confirming
              ? tx("预留并启动中…")
              : hasPendingConfirm && pendingQuoteId === quote.quote_id
                ? tx("用原请求 ID 核对/重试（上限 {0}）", [fmtMoney(quote.total_limit_cny)])
                : tx("确认本次批量渲染（上限 {0}，模拟额度）", [fmtMoney(quote.total_limit_cny)])
          }}
        </button>
      </div>
    </div>

    <div v-if="activeBatch" class="active-batch" data-testid="batch-active">
      <label v-if="batches.length > 1" class="batch-choice">
        {{ tx("查看批次") }}
        <select
          data-testid="batch-select"
          :value="activeBatch.id"
          :disabled="!!runningBatch || confirming || acting"
          @change="selectBatch"
        >
          <option v-for="b in batches" :key="b.id" :value="b.id">
            {{ b.id }} · {{ statusLabel[b.status] || b.status }}
          </option>
        </select>
      </label>
      <div class="batch-status-row">
        <strong>{{ tx("批次") }} <code>{{ activeBatch.id }}</code></strong>
        <span class="tag">{{ statusLabel[activeBatch.status] || activeBatch.status }}</span>
        <span class="tag sim">{{ tx("模拟账单") }}</span>
        <span class="small">
          {{ tx("上限 {0} = 已结算 {1} + 待核实 {2} + 已释放 {3} + 冻结中 {4}", [fmtMoney(activeBatch.total_limit_cny), fmtMoney(activeBatch.settled_cny), fmtMoney(activeBatch.unverified_cny), fmtMoney(activeBatch.released_cny), fmtMoney(activeBatch.frozen_cny)]) }}
          <b v-if="activeBatch.conservation_ok" class="ok-inline">{{ tx("（守恒 ✓）") }}</b>
        </span>
        <button
          v-if="activeBatch.status === 'queued' || activeBatch.status === 'running'"
          class="outline"
          :disabled="acting || confirming"
          data-testid="batch-cancel-btn"
          @click="cancelActiveBatch"
        >
          {{ tx("取消未开始动作") }}
        </button>
        <button
          v-if="reviewCompleted || ['partial_failed', 'failed', 'unverified', 'cancelled'].includes(activeBatch.status)"
          class="outline"
          :disabled="acting || confirming"
          data-testid="batch-resume-btn"
          @click="resumeActiveBatch"
        >
          {{ reviewCompleted ? tx("核对原任务与账单") : tx("续办/重试未完成动作") }}
        </button>
      </div>

      <p v-for="{ batchId, action: a } in historyConflicts" :key="batchId + ':' + a.id" class="warn" role="alert" data-testid="batch-history-conflict">
        {{ tx("批次 {0} 动作 #{1}（{2} · {3}）历史计费回执冲突，请核对原任务及账单。", [batchId, a.seq + 1, a.owner_label, kindLabel[a.kind] || a.kind]) }}
      </p>
      <p v-if="activeBatch.outcome.unattributed_actions?.length" class="warn" role="alert" data-testid="batch-unattributed">
        <strong>{{ tx("旧账归属待核，不能用动作释放额推断可用余额。") }}</strong>
      </p>
      <p v-if="(activeBatch.outcome.additional_risk_cny ?? 0) > 0" class="warn" role="alert" data-testid="batch-additional-risk">
        {{ tx("另有 {0} 历史尝试待核，已占用额度，未计入本次结算。", [fmtMoney(activeBatch.outcome.additional_risk_cny)]) }}
      </p>
      <div class="variant-outputs">
        <article v-for="lbl in ['A', 'B', 'C']" :key="lbl" class="out-card" :data-testid="`batch-out-${lbl}`">
          <div class="out-head">
            <b>{{ tx("版本 {0}", [lbl]) }}</b>
            <span v-if="activeBatch.outcome.variants?.[lbl]?.deliverable === false && activeBatch.outcome.variants?.[lbl]?.asset_id" class="tag">{{ tx("成片暂不可用") }}</span>
            <span v-else class="tag">{{ statusLabel[activeBatch.outcome.variants?.[lbl]?.status || 'queued'] || activeBatch.outcome.variants?.[lbl]?.status }}</span>
          </div>
          <p v-if="activeBatch.outcome.variants?.[lbl]?.error" class="err small">
            {{ txServer(activeBatch.outcome.variants?.[lbl]?.error ?? "") }}
          </p>
          <p
            v-if="activeBatch.outcome.variants?.[lbl]?.deliverable === false || activeBatch.outcome.variants?.[lbl]?.status === 'delivery_unavailable'"
            class="err small"
          >{{ txServer(activeBatch.outcome.variants?.[lbl]?.delivery_error ?? "") }}</p>
          <template v-else-if="activeBatch.outcome.variants?.[lbl]?.asset_id">
            <video
              controls
              preload="metadata"
              class="preview-video"
              :src="assetUrl(activeBatch.outcome.variants?.[lbl]?.asset_id)"
            />
            <p class="small meta">
              {{ tx("资产") }} <code>{{ activeBatch.outcome.variants?.[lbl]?.asset_id }}</code> {{ tx("· 实测 {0}s · 分支 r{1}", [activeBatch.outcome.variants?.[lbl]?.measured_sec?.toFixed(2), activeBatch.outcome.variants?.[lbl]?.branch_revision]) }}
            </p>
            <p v-if="activeBatch.outcome.variants?.[lbl]?.bgm" class="small meta">
              {{ tx("BGM：{0}", [activeBatch.outcome.variants?.[lbl]?.bgm?.filename]) }}
              <span v-if="activeBatch.outcome.variants?.[lbl]?.pcm_vs_r">
                {{ tx("（PCM 差异 RMS {0}）", [activeBatch.outcome.variants?.[lbl]?.pcm_vs_r?.rms_diff]) }}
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
              <th>{{ tx("动作") }}</th>
              <th>{{ tx("归属") }}</th>
              <th>{{ tx("使用方") }}</th>
              <th>{{ tx("状态") }}</th>
              <th>{{ tx("上限") }}</th>
              <th>{{ tx("已结算") }}</th>
              <th>{{ tx("待核实") }}</th>
              <th>{{ tx("已释放") }}</th>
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
  border-top: 1px solid theme("colors.neutral.200");
  padding-top: 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
}
.batch-choice select {
  max-width: 100%;
  padding: 4px;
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
  background: theme("colors.neutral.50");
  border: 1px solid theme("colors.neutral.200");
  border-radius: 2px;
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
  border-bottom: 1px solid theme("colors.neutral.200");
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
  background: theme("colors.white");
  border: 1px solid theme("colors.neutral.300");
  border-radius: 2px;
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
  border-radius: 2px;
  background: theme("colors.neutral.900");
}
.tiny {
  font-size: 11px;
}
.ok-inline {
  color: theme("colors.emerald.700");
}
.muted {
  color: theme("colors.neutral.600");
  font-size: 12px;
}
.badge {
  display: inline-block;
  font-size: 11px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 2px;
  background: theme("colors.neutral.200");
  color: theme("colors.neutral.900");
}
.badge.sim {
  background: theme("colors.amber.100");
  color: theme("colors.amber.800");
  border: 1px solid theme("colors.amber.300");
}
.primary {
  background: theme("colors.blue.700");
  color: theme("colors.white");
  border: 1px solid theme("colors.blue.700");
  border-radius: 2px;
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
  background: theme("colors.white");
  color: theme("colors.neutral.900");
  border: 1px solid theme("colors.neutral.300");
  border-radius: 2px;
  padding: 6px 12px;
  font-size: 13px;
  cursor: pointer;
}
.outline:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.err {
  color: theme("colors.rose.700");
  background: theme("colors.rose.50");
  border: 1px solid theme("colors.rose.200");
  border-radius: 2px;
  padding: 8px 10px;
  font-size: 12px;
  margin: 0;
}
.warn {
  color: theme("colors.amber.800");
  background: theme("colors.amber.50");
  border: 1px solid theme("colors.amber.200");
  border-radius: 2px;
  padding: 8px 10px;
  font-size: 12px;
  margin: 0;
}
.ok {
  color: theme("colors.emerald.800");
  background: theme("colors.emerald.50");
  border: 1px solid theme("colors.emerald.200");
  border-radius: 2px;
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
