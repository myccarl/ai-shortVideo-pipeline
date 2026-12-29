<script setup lang="ts">
import { tx, txServer } from "@/i18n";
import { metricLabel, platformLabels } from "./experimentLabels";
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { getActivePinia } from "pinia";
import client from "@/api/client";
import { extractApiError } from "@/api/webApi";
import { useAuthStore } from "@/stores/auth";
import {
  buildExperimentConfirmKey,
  buildExperimentScopePrefix,
  deletePendingIfMatches,
  emitConfirmEvent,
  getSettledRecord,
  getSucceededExperiments,
  isRequestSettled,
  markCreatedNotified,
  markRequestSettled,
  subscribeConfirmEvents,
  type ExperimentConfirmResolution,
  type PendingExperimentConfirm,
} from "./experimentPending";
import ExperimentBatch from "./ExperimentBatch.vue";
import ExperimentPublish from "./ExperimentPublish.vue";
import type { Branch } from "./sceneStudio";

interface BgmTrack {
  track_id: string;
  filename: string;
  sha256: string;
  duration_sec: number;
  bpm: number | null;
  tags: string[];
  license: string;
  authorized: boolean;
  description: string;
}

interface OptionItem {
  value: string;
  label: string;
}

interface ShotOption {
  shot_id: string;
  clip_no: number;
  seconds: number;
  visual: string;
  narration: string;
  scene_name: string;
  whole: boolean;
}

interface DiffItem {
  node?: string;
  kind?: string;
  field?: string;
  label?: string;
  message?: string;
  before?: unknown;
  after?: unknown;
  reason?: string;
  shot_id?: string;
  clip_no?: number;
  asset_id?: string | null;
  filename?: string;
  subject_id?: string;
  scene_name?: string;
  members?: string[];
  estimated_boundaries?: boolean;
  affected_shots?: string[];
}

interface RenderPathCheck {
  available: boolean;
  reason: string | null;
}

interface VariantView {
  id?: string;
  label: string;
  is_control: boolean;
  branch_id: string | null;
  branch_revision: number;
  factor: string;
  factor_label: string;
  title: string;
  intentional_changes: DiffItem[];
  input_diffs: DiffItem[];
  cascade_redos: DiffItem[];
  reused_items: DiffItem[];
  pending_outputs: DiffItem[];
  render_paths?: { whole_scene?: RenderPathCheck; per_shot?: RenderPathCheck } | null;
  bgm_intent: {
    filename: string;
    track_id: string;
    sha256: string;
    license: string;
    in_sec: number;
    out_sec: number;
    volume_ratio: number;
    fade_in_sec: number;
    fade_out_sec: number;
  } | null;
  diff_hash: string;
  status: string;
}

interface BaselineView {
  branch_id: string;
  branch_name: string;
  selected_revision: number;
  source_revision: number | null;
  final: {
    asset_id: string;
    sha256: string;
    transition: string | null;
    voice: string;
    total_seconds: number;
    provenance: { traced: boolean; source: string; order_id: string | null; reason?: string };
  };
  scenes: {
    scene_id: string;
    name: string;
    mode: string;
    boundaries_verified: boolean;
    estimated_boundaries: boolean;
    members: string[];
  }[];
  shots: {
    shot_id: string;
    clip_no: number;
    seconds: number;
    visual: string | null;
    narration: string | null;
    unknown_fields: string[];
    provenance: { traced: boolean; source: string; reason?: string };
  }[];
  unknowns: { scope: string; field: string; reason: string }[];
  has_unknowns: boolean;
  is_simulated: boolean;
}

interface ExperimentPreviewData {
  id?: string;
  request_id?: string;
  name: string;
  parent_branch_id: string;
  parent_revision: number;
  source_revision: number | null;
  platform: string;
  account: string;
  traffic_type: string;
  window_hours: number;
  primary_metric: string;
  rule_version: string;
  is_simulated: boolean;
  baseline: BaselineView;
  control?: VariantView;
  variants: VariantView[];
  preview_hash: string;
  charged_cny: number;
  notes?: string[];
  created_at?: string | null;
}

const props = defineProps<{
  projectId: string;
  branches: Branch[];
  initialBranchId: string;
  demo?: boolean;
  workspaceId?: string;
  actorId?: string;
  pendingConfirms?: Map<string, PendingExperimentConfirm>;
  onBackgroundCreated?: (experimentId: string) => void;
}>();

const emit = defineEmits<{
  close: [];
  created: [experimentId: string];
}>();

const root = "/api/v1/web/projects/" + encodeURIComponent(props.projectId);
const dialog = ref<HTMLDialogElement>();
const tab = ref<"new" | "list">("new");
const loading = ref(false);
const previewing = ref(false);
const confirming = ref(false);
const error = ref("");
const staleError = ref("");
const unresolvedNotice = ref("");
const notice = ref("");

const platforms = ref<OptionItem[]>([]);
const platformNames = platformLabels();
const variantStatuses: Record<string, string> = { draft: tx("草稿"), ready: tx("已就绪"), completed: tx("已完成") };
const transitions: Record<string, string> = { cut: tx("硬切"), fade: tx("场间淡入淡出") };
const licenses: Record<string, string> = {
  generated: tx("合成音乐"), licensed: tx("已获授权"), owned: tx("自有版权"),
  royalty_free: tx("免版税"), cc0: "CC0", "cc-by": "CC BY", unknown: tx("未知"),
};
const importsEnabled = ref(false);
const trafficTypes = ref<OptionItem[]>([]);
const primaryMetrics = ref<OptionItem[]>([]);
const bgmCatalog = ref<BgmTrack[]>([]);
const shots = ref<ShotOption[]>([]);
const experiments = ref<ExperimentPreviewData[]>([]);
const selectedExp = ref<ExperimentPreviewData | null>(null);

const activeBranches = computed(() => props.branches.filter((b) => !b.archived));

const expName = ref(tx("蓝色手冲杯三版发布实验"));
const parentBranchId = ref(props.initialBranchId || activeBranches.value[0]?.id || "");
const parentRevision = ref(
  activeBranches.value.find((b) => b.id === parentBranchId.value)?.head || 1,
);
const platform = ref("douyin");
const account = ref("demo-account");
const trafficType = ref("organic");
const windowHours = ref(72);
const primaryMetric = ref("completion_rate");

const hookShotId = ref("");
const hookNarration = ref(tx("手冲总发苦？"));
const openingShotId = ref("");
const openingVisual = ref(tx("俯拍蓝色手冲杯，保留首帧光影展示釉面"));
const bgmFilename = ref("");
const bgmInSec = ref(0);
const bgmVolume = ref(0.3);
const bgmFadeIn = ref(0.5);
const bgmFadeOut = ref(0.5);

const previewData = ref<ExperimentPreviewData | null>(null);
const previewDirty = ref(false);
const listError = ref("");
let previewSeq = 0;
let confirmSeq = 0;
let shotSeq = 0;
let listSeq = 0;
let listEpoch = 0;
let previewAbort: AbortController | null = null;
const pendingConfirms = props.pendingConfirms ?? new Map<string, PendingExperimentConfirm>();
const hasUnresolvedForActive = ref(false);
const activeRetryRequestId = ref<string | null>(null);
let unmounted = false;
let unsubscribeConfirm: (() => void) | null = null;

const UNRESOLVED_MSG =
  tx("结果待确认（网络中断或超时，服务端可能已创建）；已保留原请求 ID，请先核对实验列表或沿用原 ID 重试。");

const resolvedWorkspaceId = computed(() => {
  if (props.workspaceId) return props.workspaceId;
  const pinia = getActivePinia();
  if (pinia) {
    try {
      const auth = useAuthStore(pinia);
      if (auth.me?.workspace?.id) return auth.me.workspace.id;
    } catch {
      // fall back cleanly when store isn't registered
    }
  }
  return "default";
});

const resolvedActorId = computed(() => {
  if (props.actorId) return props.actorId;
  const pinia = getActivePinia();
  if (pinia) {
    try {
      const auth = useAuthStore(pinia);
      if (auth.me?.user_id || auth.me?.username) return auth.me.user_id || auth.me.username;
    } catch {
      // fall back cleanly when store isn't registered
    }
  }
  return "local";
});

function getScopePrefix(): string {
  return buildExperimentScopePrefix(resolvedWorkspaceId.value, resolvedActorId.value, props.projectId);
}

function isIndeterminateError(e: unknown): boolean {
  const status = (e as { response?: { status?: number } })?.response?.status;
  return !status || status >= 500;
}

function scopeEntries(): PendingExperimentConfirm[] {
  const prefix = getScopePrefix();
  return [...pendingConfirms.values()].filter((p) => p.scope_prefix === prefix);
}

function syncUnresolvedIndicator() {
  const prefix = getScopePrefix();
  const activeHash = previewData.value?.preview_hash;
  const activeEntry = activeHash
    ? pendingConfirms.get(buildExperimentConfirmKey(prefix, activeHash))
    : undefined;
  if (activeEntry && (activeEntry.state === "unresolved" || activeEntry.state === "submitting")) {
    activeRetryRequestId.value = activeEntry.request_id;
    hasUnresolvedForActive.value = true;
  } else {
    activeRetryRequestId.value = null;
    hasUnresolvedForActive.value = false;
  }
  const hasAnyPending = scopeEntries().some(
    (p) => p.state === "unresolved" || (p.state === "submitting" && !confirming.value),
  );
  if (hasAnyPending) {
    if (!unresolvedNotice.value) unresolvedNotice.value = UNRESOLVED_MSG;
  } else {
    unresolvedNotice.value = "";
  }
}

function upsertExperiment(data: ExperimentPreviewData) {
  if (!data.id) return;
  const idx = experiments.value.findIndex((e) => e.id === data.id);
  if (idx >= 0) {
    experiments.value = experiments.value.map((e, i) => (i === idx ? data : e));
  } else {
    experiments.value = [data, ...experiments.value];
  }
}

function notifyCreatedOnce(scopePrefix: string, expId?: string) {
  if (!expId) return;
  if (!markCreatedNotified(pendingConfirms, scopePrefix, expId)) return;
  if (unmounted) {
    props.onBackgroundCreated?.(expId);
  } else {
    emit("created", expId);
  }
}

function applySuccessToView(
  data: ExperimentPreviewData,
  meta: { scope_prefix: string; preview_hash: string; request_id: string; source: "post" | "list" },
  opts: { isCurrentPostCall?: boolean; preserveSelection?: boolean; silentNotice?: boolean } = {},
) {
  if (unmounted || meta.scope_prefix !== getScopePrefix()) return;
  listEpoch++;
  upsertExperiment(data);
  const confirmKey = buildExperimentConfirmKey(meta.scope_prefix, meta.preview_hash);
  const newerPending = pendingConfirms.get(confirmKey);
  const belongsToNewerRequest = Boolean(newerPending && newerPending.request_id !== meta.request_id);
  const isViewingThisPreview =
    !belongsToNewerRequest &&
    previewData.value?.preview_hash === meta.preview_hash &&
    (!activeRetryRequestId.value || activeRetryRequestId.value === meta.request_id);

  if (isViewingThisPreview) {
    // Only clear current preview; late X preview responses are guarded by pendingAtStart snapshot in runPreview().
    previewing.value = false;
    previewData.value = null;
    previewDirty.value = false;
    activeRetryRequestId.value = null;
    hasUnresolvedForActive.value = false;
    confirming.value = false;
    if (!opts.preserveSelection) {
      selectedExp.value = data;
      tab.value = "list";
    }
  } else if (meta.source === "list" && !previewData.value && !opts.preserveSelection) {
    selectedExp.value = data;
  } else if (meta.source === "list" && !belongsToNewerRequest && activeRetryRequestId.value === meta.request_id) {
    activeRetryRequestId.value = null;
    hasUnresolvedForActive.value = false;
  }

  syncUnresolvedIndicator();

  if (opts.silentNotice) return;
  if (isViewingThisPreview) {
    notice.value =
      meta.source === "list"
        ? tx("已核对到实验「{0}」，生成三条独立草案分支（未渲染、未扣费）。", [data.name])
        : tx("已创建实验「{0}」，生成三条独立草案分支（未渲染、未扣费）。", [data.name]);
  } else if (opts.isCurrentPostCall || meta.source === "post" || meta.source === "list") {
    notice.value = tx("先前提交的实验「{0}」已创建成功（当前新预览已保留）。", [data.name]);
  }
}

function finalizeConfirmedSuccess(
  data: ExperimentPreviewData,
  meta: { scope_prefix: string; preview_hash: string; request_id: string; source: "post" | "list" },
  opts: { isCurrentPostCall?: boolean; skipLocalView?: boolean } = {},
): boolean {
  const firstSettlement = markRequestSettled(
    pendingConfirms,
    meta.scope_prefix,
    meta.request_id,
    "succeeded",
    data as unknown as Record<string, unknown>,
  );
  const confirmKey = buildExperimentConfirmKey(meta.scope_prefix, meta.preview_hash);
  deletePendingIfMatches(pendingConfirms, confirmKey, meta.request_id);
  if (!firstSettlement) {
    // Already settled (e.g. GET hit before late POST, or duplicate notification): ensure view stays consistent without re-notifying.
    if (!unmounted && meta.scope_prefix === getScopePrefix()) syncUnresolvedIndicator();
    return false;
  }
  if (!unmounted && !opts.skipLocalView) {
    applySuccessToView(data, meta, { isCurrentPostCall: opts.isCurrentPostCall });
  }
  notifyCreatedOnce(meta.scope_prefix, data.id);
  // Exclude self listener so the originating component never handles its own success event twice!
  emitConfirmEvent(
    pendingConfirms,
    {
      scope_prefix: meta.scope_prefix,
      preview_hash: meta.preview_hash,
      request_id: meta.request_id,
      source: meta.source,
      outcome: "succeeded",
      experiment: data as unknown as Record<string, unknown>,
    },
    onConfirmEvent,
  );
  return true;
}

function onConfirmEvent(event: ExperimentConfirmResolution) {
  if (unmounted || event.scope_prefix !== getScopePrefix()) return;
  if (event.outcome === "succeeded" && event.experiment) {
    applySuccessToView(event.experiment as unknown as ExperimentPreviewData, {
      scope_prefix: event.scope_prefix,
      preview_hash: event.preview_hash,
      request_id: event.request_id,
      source: event.source,
    });
  } else if (event.outcome === "unresolved") {
    unresolvedNotice.value = UNRESOLVED_MSG;
    syncUnresolvedIndicator();
  } else if (event.outcome === "rejected") {
    syncUnresolvedIndicator();
    const isViewing =
      previewData.value?.preview_hash === event.preview_hash &&
      (!activeRetryRequestId.value || activeRetryRequestId.value === event.request_id);
    if (isViewing) {
      error.value = extractApiError(event.error);
    } else if (event.error) {
      staleError.value = tx("上次提交未成功：{0}", [extractApiError(event.error)]);
    }
  }
}

const controlArm = computed(() => {
  if (!previewData.value) return null;
  if (previewData.value.control) return previewData.value.control;
  return previewData.value.variants.find((v) => v.is_control) || null;
});

const draftArms = computed(() =>
  previewData.value ? previewData.value.variants.filter((v) => !v.is_control) : [],
);

function buildPayload() {
  return {
    name: expName.value.trim(),
    parent_branch_id: parentBranchId.value,
    parent_revision: Number(parentRevision.value),
    platform: platform.value,
    account: account.value.trim(),
    traffic_type: trafficType.value,
    window_hours: Number(windowHours.value),
    primary_metric: primaryMetric.value,
    variants: [
      {
        label: "A",
        factor: "hook",
        shot_id: hookShotId.value,
        narration: hookNarration.value,
      },
      {
        label: "B",
        factor: "opening_shot",
        shot_id: openingShotId.value,
        visual: openingVisual.value,
      },
      {
        label: "C",
        factor: "bgm",
        bgm: {
          filename: bgmFilename.value,
          in_sec: Number(bgmInSec.value),
          volume_ratio: Number(bgmVolume.value),
          fade_in_sec: Number(bgmFadeIn.value),
          fade_out_sec: Number(bgmFadeOut.value),
        },
      },
    ],
  };
}

function invalidatePreview() {
  if (previewAbort) {
    previewAbort.abort();
    previewAbort = null;
  }
  previewSeq++;
  confirmSeq++;
  previewing.value = false;
  confirming.value = false;
  // IMPORTANT: never clear pendingConfirms here so returning to an unresolved preview reuses its original request_id!
  if (previewData.value) {
    previewData.value = null;
    previewDirty.value = true;
  }
  activeRetryRequestId.value = null;
  hasUnresolvedForActive.value = false;
  notice.value = "";
  syncUnresolvedIndicator();
}

watch(
  [
    expName,
    parentBranchId,
    parentRevision,
    platform,
    account,
    trafficType,
    windowHours,
    primaryMetric,
    hookShotId,
    hookNarration,
    openingShotId,
    openingVisual,
    bgmFilename,
    bgmInSec,
    bgmVolume,
    bgmFadeIn,
    bgmFadeOut,
  ],
  () => {
    invalidatePreview();
  },
);

async function loadShotsForBranch(bid: string, revNum?: number) {
  if (!bid || props.demo) return;
  const seq = ++shotSeq;
  try {
    const query = revNum ? `?revision=${revNum}` : "";
    const { data } = await client.get(`${root}/branches/${encodeURIComponent(bid)}/graph${query}`);
    if (unmounted || seq !== shotSeq) return;
    const list: ShotOption[] = [];
    for (const s of data.scenes || []) {
      if (s.included === false) continue;
      for (const k of s.members || []) {
        const sh = data.shots?.[k];
        if (!sh) continue;
        list.push({
          shot_id: k,
          clip_no: sh.clip_no,
          seconds: sh.seconds,
          visual: sh.visual || "",
          narration: sh.narration || "",
          scene_name: s.name,
          whole: Boolean(s.whole),
        });
      }
    }
    shots.value = list;
    if (list.length) {
      if (!list.some((s) => s.shot_id === hookShotId.value)) hookShotId.value = list[0].shot_id;
      if (!list.some((s) => s.shot_id === openingShotId.value)) openingShotId.value = list[0].shot_id;
    }
  } catch (e) {
    if (unmounted || seq !== shotSeq) return;
    error.value = extractApiError(e);
  }
}

function onBranchChange() {
  const b = activeBranches.value.find((x) => x.id === parentBranchId.value);
  if (b) parentRevision.value = b.head;
  void loadShotsForBranch(parentBranchId.value, parentRevision.value);
}

async function refreshList(
  mode: "init" | "create" | "verify" | "retry",
  retryOnStale = true,
): Promise<boolean> {
  if (props.demo) return true;
  const seq = ++listSeq;
  const epochAtStart = listEpoch;
  try {
    const { data } = await client.get(`${root}/experiments`);
    if (unmounted || seq !== listSeq) return false;
    const prefix = getScopePrefix();
    const incoming: ExperimentPreviewData[] = data.experiments || [];
    // Merge any confirmed experiments recorded during/before this GET so a stale snapshot never drops a background success.
    const merged = [...incoming];
    const seenIds = new Set(merged.map((x) => x.id).filter(Boolean));
    for (const raw of getSucceededExperiments(pendingConfirms, prefix)) {
      const exp = raw as unknown as ExperimentPreviewData;
      if (exp.id && !seenIds.has(exp.id)) {
        merged.unshift(exp);
        seenIds.add(exp.id);
      }
    }
    const staleSnapshot = epochAtStart !== listEpoch;
    experiments.value = merged;
    listError.value = "";

    // Snapshot user's current target BEFORE batch-reconciling matched pending records.
    const intendedRequestId = activeRetryRequestId.value;
    const intendedPreviewHash = previewData.value?.preview_hash || null;

    const byRequestId = new Map<string, ExperimentPreviewData>();
    for (const item of merged) {
      if (item.request_id) byRequestId.set(item.request_id, item);
    }
    const matched: Array<{ entry: PendingExperimentConfirm; exp: ExperimentPreviewData }> = [];
    if (byRequestId.size) {
      for (const entry of pendingConfirms.values()) {
        if (entry.scope_prefix !== prefix) continue;
        const hit = byRequestId.get(entry.request_id);
        if (hit) matched.push({ entry, exp: hit });
      }
    }

    // Pass 1: settle state, notify parent once, broadcast to OTHER dialogs (skip local view updates until pass 2).
    for (const { entry, exp } of matched) {
      finalizeConfirmedSuccess(
        exp,
        {
          scope_prefix: entry.scope_prefix,
          preview_hash: entry.preview_hash,
          request_id: entry.request_id,
          source: "list",
        },
        { skipLocalView: true },
      );
    }

    // Pass 2: select detail and update active preview ONCE according to user's original intent before the batch!
    if (matched.length) {
      listEpoch++;
      for (const { exp } of matched) upsertExperiment(exp);
      const target =
        (intendedRequestId ? matched.find((m) => m.entry.request_id === intendedRequestId) : undefined) ||
        (intendedPreviewHash ? matched.find((m) => m.entry.preview_hash === intendedPreviewHash) : undefined) ||
        (!previewData.value ? matched[0] : undefined);
      if (target) {
        const confirmKey = buildExperimentConfirmKey(prefix, target.entry.preview_hash);
        const newerPending = pendingConfirms.get(confirmKey);
        const belongsToNewer = Boolean(newerPending && newerPending.request_id !== target.entry.request_id);
        const isViewingTarget =
          !belongsToNewer &&
          intendedPreviewHash === target.entry.preview_hash &&
          (!intendedRequestId || intendedRequestId === target.entry.request_id);
        if (isViewingTarget) {
          previewing.value = false;
          previewData.value = null;
          previewDirty.value = false;
          activeRetryRequestId.value = null;
          hasUnresolvedForActive.value = false;
          confirming.value = false;
          selectedExp.value = target.exp;
          tab.value = "list";
          notice.value =
            matched.length > 1
              ? tx("已核对到实验「{0}」（同时核对完成 {1} 条记录）。", [target.exp.name, matched.length])
              : tx("已核对到实验「{0}」，生成三条独立草案分支（未渲染、未扣费）。", [target.exp.name]);
        } else if (!previewData.value) {
          selectedExp.value = target.exp;
          notice.value = tx("已核对到实验「{0}」，生成三条独立草案分支（未渲染、未扣费）。", [target.exp.name]);
        } else {
          notice.value = tx("先前提交的实验「{0}」已创建成功（当前新预览已保留）。", [target.exp.name]);
        }
      } else if (previewData.value) {
        notice.value = tx("先前提交的实验「{0}」已创建成功（当前新预览已保留）。", [matched[0].exp.name]);
      }
      syncUnresolvedIndicator();
    } else if (!selectedExp.value && merged.length) {
      selectedExp.value = merged[0];
    }

    if (staleSnapshot && retryOnStale) {
      void refreshList(mode, false);
    }
    return true;
  } catch (e) {
    if (unmounted || seq !== listSeq) return false;
    // Never clear pendingConfirms on list refresh failure — stale lists must not be treated as proof of absence.
    const detail = extractApiError(e);
    if (mode === "verify") {
      listError.value = tx("本次核对失败，当前列表可能未更新：{0}", [detail]);
    } else if (mode === "create") {
      listError.value = tx("实验已创建，但刷新列表失败：{0}", [detail]);
    } else {
      listError.value = tx("刷新列表失败，当前列表可能未更新：{0}", [detail]);
    }
    return false;
  }
}

function onVerifyList() {
  tab.value = "list";
  void refreshList("verify");
}

async function init() {
  if (props.demo) return;
  loading.value = true;
  error.value = "";
  syncUnresolvedIndicator();
  try {
    const { data } = await client.get(`${root}/experiments/options`);
    if (unmounted) return;
    platforms.value = data.platforms || [];
    importsEnabled.value = data.import_enabled === true;
    trafficTypes.value = data.traffic_types || [];
    primaryMetrics.value = data.primary_metrics || [];
    bgmCatalog.value = data.bgm_catalog || [];
    const firstAuthorized = bgmCatalog.value.find((t) => t.authorized);
    if (firstAuthorized && !bgmFilename.value) bgmFilename.value = firstAuthorized.filename;
    if (parentBranchId.value) await loadShotsForBranch(parentBranchId.value, parentRevision.value);
    await refreshList("init");
  } catch (e) {
    if (!unmounted) error.value = extractApiError(e);
  } finally {
    if (!unmounted) loading.value = false;
  }
}

async function runPreview() {
  if (props.demo || confirming.value) return;
  error.value = "";
  staleError.value = "";
  notice.value = "";
  previewDirty.value = false;
  if (previewAbort) previewAbort.abort();
  const controller = new AbortController();
  previewAbort = controller;
  const seq = ++previewSeq;
  const startPrefix = getScopePrefix();
  // Snapshot pending requests active when THIS preview started so a late X response cannot re-arm a settled X.
  const pendingAtStart = new Map<string, string>();
  for (const entry of pendingConfirms.values()) {
    if (entry.scope_prefix === startPrefix) {
      pendingAtStart.set(entry.preview_hash, entry.request_id);
    }
  }
  previewing.value = true;
  try {
    const { data } = await client.post(`${root}/experiments/preview`, buildPayload(), {
      signal: controller.signal,
    });
    if (unmounted || seq !== previewSeq) return;
    const origReqId = pendingAtStart.get(data.preview_hash);
    if (origReqId) {
      const settled = getSettledRecord(pendingConfirms, startPrefix, origReqId);
      const confirmKey = buildExperimentConfirmKey(startPrefix, data.preview_hash);
      const activeEntry = pendingConfirms.get(confirmKey);
      const belongsToNewer = Boolean(activeEntry && activeEntry.request_id !== origReqId);
      if (settled?.outcome === "succeeded" && !belongsToNewer) {
        // This exact pending submission already succeeded while the preview request was in flight — do NOT re-arm!
        previewData.value = null;
        activeRetryRequestId.value = null;
        hasUnresolvedForActive.value = false;
        previewDirty.value = false;
        if (settled.experiment) {
          const exp = settled.experiment as unknown as ExperimentPreviewData;
          upsertExperiment(exp);
          selectedExp.value = exp;
          notice.value = tx("已核对到实验「{0}」，生成三条独立草案分支（未渲染、未扣费）。", [exp.name]);
        }
        syncUnresolvedIndicator();
        return;
      }
    }
    previewData.value = data;
    syncUnresolvedIndicator();
  } catch (e: unknown) {
    if (unmounted || seq !== previewSeq) return;
    const maybeErr = e as { name?: string; code?: string };
    if (maybeErr?.name === "CanceledError" || maybeErr?.code === "ERR_CANCELED") return;
    previewData.value = null;
    error.value = extractApiError(e);
  } finally {
    if (seq === previewSeq) previewing.value = false;
  }
}

async function confirmCreate() {
  if (props.demo || !previewData.value || confirming.value) return;
  error.value = "";
  staleError.value = "";
  listError.value = "";
  notice.value = "";
  const activeHash = previewData.value.preview_hash;
  const prefix = getScopePrefix();
  const confirmKey = buildExperimentConfirmKey(prefix, activeHash);
  // Retain exact request_id and payload scoped by (workspace, actor, project, preview_hash) across edits & dialog reopen.
  let reqRecord = pendingConfirms.get(confirmKey);

  // If the user clicked a retry/verify button whose original record already settled or vanished, NEVER rotate to a new UUID!
  if (activeRetryRequestId.value) {
    const retryId = activeRetryRequestId.value;
    const settled = getSettledRecord(pendingConfirms, prefix, retryId);
    if (settled?.outcome === "succeeded" && settled.experiment) {
      applySuccessToView(settled.experiment as unknown as ExperimentPreviewData, {
        scope_prefix: prefix,
        preview_hash: activeHash,
        request_id: retryId,
        source: "post",
      });
      return;
    }
    if (!reqRecord || reqRecord.request_id !== retryId || settled) {
      activeRetryRequestId.value = null;
      hasUnresolvedForActive.value = false;
      syncUnresolvedIndicator();
      notice.value = tx("原待确认请求已完成或已失效，请先刷新列表核对后再决定是否新建。");
      await refreshList("verify");
      return;
    }
  }

  if (!reqRecord) {
    const requestId = crypto.randomUUID();
    reqRecord = {
      request_id: requestId,
      preview_hash: activeHash,
      scope_prefix: prefix,
      payload: {
        ...buildPayload(),
        request_id: requestId,
        preview_hash: activeHash,
      },
      state: "submitting",
    };
    pendingConfirms.set(confirmKey, reqRecord);
  } else {
    reqRecord.state = "submitting";
  }
  const seq = ++confirmSeq;
  const submittedRecord = reqRecord;
  confirming.value = true;
  try {
    const { data } = await client.post(`${root}/experiments`, submittedRecord.payload);
    const meta = {
      scope_prefix: submittedRecord.scope_prefix,
      preview_hash: submittedRecord.preview_hash,
      request_id: submittedRecord.request_id,
      source: "post" as const,
    };
    const newlySettled = finalizeConfirmedSuccess(data, meta, { isCurrentPostCall: true });
    if (!unmounted && newlySettled) {
      await refreshList("create");
    }
  } catch (e: unknown) {
    // Late failure after verified success (e.g. GET hit first) MUST be ignored — never re-open pending state!
    if (isRequestSettled(pendingConfirms, submittedRecord.scope_prefix, submittedRecord.request_id)) {
      return;
    }
    if (isIndeterminateError(e)) {
      // Only mark unresolved if this exact request_id is still the active pending entry for this preview_hash.
      const currentEntry = pendingConfirms.get(confirmKey);
      if (currentEntry && currentEntry.request_id === submittedRecord.request_id) {
        currentEntry.state = "unresolved";
      }
      if (!unmounted) {
        unresolvedNotice.value = UNRESOLVED_MSG;
        syncUnresolvedIndicator();
      }
      emitConfirmEvent(
        pendingConfirms,
        {
          scope_prefix: submittedRecord.scope_prefix,
          preview_hash: submittedRecord.preview_hash,
          request_id: submittedRecord.request_id,
          source: "post",
          outcome: "unresolved",
          error: e,
        },
        onConfirmEvent,
      );
    } else {
      markRequestSettled(pendingConfirms, submittedRecord.scope_prefix, submittedRecord.request_id, "rejected");
      deletePendingIfMatches(pendingConfirms, confirmKey, submittedRecord.request_id);
      if (!unmounted) {
        const isCurrentConfirm =
          seq === confirmSeq &&
          previewData.value?.preview_hash === submittedRecord.preview_hash &&
          (!activeRetryRequestId.value || activeRetryRequestId.value === submittedRecord.request_id);
        syncUnresolvedIndicator();
        if (isCurrentConfirm) {
          error.value = extractApiError(e);
        } else {
          // Never leak an old confirmation failure into the active new preview's error banner.
          staleError.value = tx("上次提交未成功：{0}", [extractApiError(e)]);
        }
      }
      emitConfirmEvent(
        pendingConfirms,
        {
          scope_prefix: submittedRecord.scope_prefix,
          preview_hash: submittedRecord.preview_hash,
          request_id: submittedRecord.request_id,
          source: "post",
          outcome: "rejected",
          error: e,
        },
        onConfirmEvent,
      );
    }
  } finally {
    if (!unmounted && seq === confirmSeq) confirming.value = false;
  }
}

function summarizeItem(it: DiffItem): string {
  if (it.message) return txServer(it.message);
  if (it.label) return txServer(it.label);
  if (it.kind === "whole_scene_video") {
    const count = it.members?.length ?? 0;
    return tx("{0} 整场视频（含 {1} 镜，估算边界）", [txServer(it.scene_name ?? tx("整场")), count]);
  }
  if (it.kind === "video") return tx("镜 {0} 视频", [it.clip_no ?? it.shot_id ?? ""]);
  if (it.kind === "frame") return tx("镜 {0} 首帧", [it.clip_no ?? it.shot_id ?? ""]);
  if (it.kind === "subject") return tx("商品 {0}", [it.subject_id ?? ""]);
  if (it.kind === "voice_and_captions") return tx("原旁白与字幕");
  if (it.kind === "bgm") return tx("音乐 {0}", [it.filename ?? ""]);
  if (it.kind === "final") return tx("原片成片");
  if (it.field === "narration") return tx("镜 {0} 旁白 → 「{1}」", [it.clip_no ?? "", String(it.after ?? "")]);
  if (it.field === "visual") return tx("镜 {0} 画面 → 「{1}」", [it.clip_no ?? "", String(it.after ?? "")]);
  if (it.field === "bgm") return tx("音乐 → {0}", [String((it.after as { filename?: string } | undefined)?.filename ?? "")]);
  return JSON.stringify(it);
}

onMounted(() => {
  unsubscribeConfirm = subscribeConfirmEvents(pendingConfirms, onConfirmEvent);
  dialog.value?.showModal?.();
  void init();
});

onBeforeUnmount(() => {
  unmounted = true;
  if (unsubscribeConfirm) {
    unsubscribeConfirm();
    unsubscribeConfirm = null;
  }
  previewSeq++;
  shotSeq++;
  listSeq++;
  if (previewAbort) previewAbort.abort();
});
</script>

<template>
  <dialog ref="dialog" class="exp-dialog" :aria-label="tx('发布实验')" @cancel.prevent="emit('close')">
    <div class="exp-shell">
      <header class="exp-bar">
        <strong>{{ tx("发布实验") }}</strong>
        <span v-if="demo" class="tag">{{ tx("只读演示") }}</span>
        <span v-else-if="tab === 'list' && selectedExp?.id" class="tag">{{ tx("离线渲染 · 模拟账单") }}</span>
        <span v-else class="tag">{{ tx("仅预览与草案 · 不渲染不扣费") }}</span>
        <div class="exp-tabs">
          <button :class="{ active: tab === 'new' }" data-testid="exp-tab-new" @click="tab = 'new'">
            {{ tx("新建与预览") }}
          </button>
          <button :class="{ active: tab === 'list' }" data-testid="exp-tab-list" @click="tab = 'list'">
            {{ tx("已创建（{0}）", [experiments.length]) }}
          </button>
        </div>
        <button class="outline ml-auto" data-testid="exp-close-btn" @click="emit('close')">{{ tx("关闭") }}</button>
      </header>

      <div class="exp-body">
        <p v-if="demo" class="warn">{{ tx("只读演示模式下不开放发布实验写入。") }}</p>
        <p v-if="error" class="err" role="alert" data-testid="exp-error">{{ error }}</p>
        <p v-if="unresolvedNotice" class="warn" role="status" data-testid="exp-unresolved-notice">
          {{ unresolvedNotice }}
          <button class="outline" @click="onVerifyList">{{ tx("刷新列表核对") }}</button>
        </p>
        <p v-if="staleError" class="warn" role="status" data-testid="exp-stale-error">{{ staleError }}</p>
        <p v-if="notice" class="ok" role="status" data-testid="exp-notice">{{ notice }}</p>
        <p v-if="loading" class="muted">{{ tx("正在加载本地曲库与实验列表…") }}</p>

        <template v-else-if="tab === 'new' && !demo">
          <section class="card">
            <h3 class="font-serif">{{ tx("1. 选择基准原片 R 与观察条件") }}</h3>
            <div class="grid">
              <label>
                {{ tx("实验名称") }}
                <input v-model="expName" data-testid="exp-name-input" maxlength="120" />
              </label>
              <label>
                {{ tx("基准分支 R") }}
                <select v-model="parentBranchId" data-testid="exp-branch-select" @change="onBranchChange">
                  <option v-for="b in activeBranches" :key="b.id" :value="b.id">
                    {{ txServer(b.name) }}{{ tx("（r{0}）", [b.head]) }}
                  </option>
                </select>
              </label>
              <label>
                {{ tx("基准修订号") }}
                <input
                  v-model.number="parentRevision"
                  type="number"
                  min="1"
                  data-testid="exp-revision-input"
                  @change="loadShotsForBranch(parentBranchId, parentRevision)"
                />
              </label>
              <label>
                {{ tx("平台") }}
                <select v-model="platform" data-testid="exp-platform-select">
                  <option v-for="p in platforms" :key="p.value" :value="p.value">{{ txServer(p.label) }}</option>
                </select>
              </label>
              <label>
                {{ tx("发布账号") }}
                <input v-model="account" data-testid="exp-account-input" maxlength="80" />
              </label>
              <label>
                {{ tx("流量类型") }}
                <select v-model="trafficType" data-testid="exp-traffic-select">
                  <option v-for="t in trafficTypes" :key="t.value" :value="t.value">{{ txServer(t.label) }}</option>
                </select>
              </label>
              <label>
                {{ tx("观察窗口（小时）") }}
                <input v-model.number="windowHours" type="number" min="24" max="720" data-testid="exp-window-input" />
              </label>
              <label>
                {{ tx("主指标") }}
                <select v-model="primaryMetric" data-testid="exp-metric-select">
                  <option v-for="m in primaryMetrics" :key="m.value" :value="m.value">{{ txServer(m.label) }}</option>
                </select>
              </label>
            </div>
          </section>

          <section class="card">
            <h3 class="font-serif">{{ tx("2. 配置平行三版 A / B / C") }}</h3>
            <div class="variant-grid">
              <div class="vbox">
                <h4>{{ tx("A · 钩子旁白") }}</h4>
                <label>
                  {{ tx("目标镜头") }}
                  <select v-model="hookShotId" data-testid="exp-a-shot">
                    <option v-for="s in shots" :key="s.shot_id" :value="s.shot_id">
                      {{ tx("镜 {0}（{1}s · {2}{3}）", [s.clip_no, s.seconds, txServer(s.scene_name), s.whole ? tx(" · 整场") : ""]) }}
                    </option>
                  </select>
                </label>
                <label>
                  {{ tx("新旁白") }}
                  <textarea v-model="hookNarration" rows="2" maxlength="500" data-testid="exp-a-narration" />
                </label>
              </div>

              <div class="vbox">
                <h4>{{ tx("B · 开头画面") }}</h4>
                <label>
                  {{ tx("目标镜头") }}
                  <select v-model="openingShotId" data-testid="exp-b-shot">
                    <option v-for="s in shots" :key="s.shot_id" :value="s.shot_id">
                      {{ tx("镜 {0}（{1}s · {2}{3}）", [s.clip_no, s.seconds, txServer(s.scene_name), s.whole ? tx(" · 整场") : ""]) }}
                    </option>
                  </select>
                </label>
                <label>
                  {{ tx("新画面描述") }}
                  <textarea v-model="openingVisual" rows="2" maxlength="2500" data-testid="exp-b-visual" />
                </label>
              </div>

              <div class="vbox">
                <h4>{{ tx("C · 背景音乐（仅保存意向）") }}</h4>
                <label>
                  {{ tx("本地已授权曲目") }}
                  <select v-model="bgmFilename" data-testid="exp-c-bgm">
                    <option v-for="t in bgmCatalog" :key="t.filename" :value="t.filename" :disabled="!t.authorized">
                      {{ t.filename }}{{ tx("（{0}s · {1}）", [t.duration_sec, licenses[t.license] ?? t.license]) }}
                    </option>
                  </select>
                </label>
                <div class="mini-grid">
                  <label>
                    {{ tx("音量") }}
                    <input v-model.number="bgmVolume" type="number" min="0.05" max="1" step="0.05" />
                  </label>
                  <label>
                    {{ tx("入点(s)") }}
                    <input v-model.number="bgmInSec" type="number" min="0" step="0.5" />
                  </label>
                  <label>
                    {{ tx("淡入(s)") }}
                    <input v-model.number="bgmFadeIn" type="number" min="0" max="10" step="0.1" />
                  </label>
                  <label>
                    {{ tx("淡出(s)") }}
                    <input v-model.number="bgmFadeOut" type="number" min="0" max="10" step="0.1" />
                  </label>
                </div>
              </div>
            </div>

            <div class="actions">
              <button class="primary" :disabled="previewing || confirming" data-testid="exp-preview-btn" @click="runPreview">
                {{ previewing ? tx("预览计算中…") : tx("生成三版差异预览") }}
              </button>
              <button class="outline" @click="emit('close')">{{ tx("取消") }}</button>
              <span v-if="previewDirty" class="warn-inline" data-testid="exp-dirty-hint">
                {{ tx("参数已变更，请重新预览后再确认。") }}
              </span>
            </div>
          </section>

          <section v-if="previewData" class="card" data-testid="exp-preview-result">
            <h3 class="font-serif">{{ tx("3. 预览差异与冻结证据（¥0.00）") }}</h3>
            <div class="baseline-box">
              <div>
                <b>{{ tx("R 基准对照") }}</b> {{ tx("· {0}（选用修订 r{1} / 来源修订 {2}）", [txServer(previewData.baseline.branch_name), previewData.baseline.selected_revision, previewData.baseline.source_revision ?? tx("未知")]) }}
                <span v-if="previewData.is_simulated" class="tag sim">{{ tx("模拟数据") }}</span>
              </div>
              <div class="meta">
                {{ tx("成片资产 {0} · SHA-256", [previewData.baseline.final.asset_id]) }}
                <code>{{ previewData.baseline.final.sha256.slice(0, 12) }}</code> {{ tx("· 转场 {0} · 规则 {1} · 摘要", [transitions[previewData.baseline.final.transition ?? ""] ?? tx("未知"), previewData.rule_version]) }}
                <code>{{ previewData.preview_hash.slice(0, 12) }}</code>
              </div>
              <div v-if="previewData.baseline.has_unknowns" class="warn" data-testid="exp-unknowns">
                {{ tx("存在 {0} 项未证实字段，已按未知记录（未用草稿补值）。", [previewData.baseline.unknowns.length]) }}
              </div>
            </div>

            <div class="tree-grid">
              <article v-if="controlArm" class="v-card control">
                <h4>R · {{ txServer(controlArm.title) }}</h4>
                <p class="muted">{{ tx("原片对照，不重复生成。") }}</p>
                <p class="small">{{ tx("复用：{0}", [controlArm.reused_items.map(summarizeItem).join(tx("、"))]) }}</p>
              </article>

              <article v-for="v in draftArms" :key="v.label" class="v-card" :data-testid="`exp-variant-${v.label}`">
                <h4>{{ v.label }} · {{ txServer(v.factor_label) }}</h4>
                <div class="block">
                  <b>{{ tx("主动改动") }}</b>
                  <ul>
                    <li v-for="(it, idx) in v.intentional_changes" :key="idx">{{ summarizeItem(it) }}</li>
                  </ul>
                </div>
                <div v-if="v.cascade_redos.length" class="block warn-block">
                  <b>{{ tx("连带重做") }}</b>
                  <ul>
                    <li v-for="(it, idx) in v.cascade_redos" :key="idx">
                      {{ summarizeItem(it) }}
                      <span v-if="it.estimated_boundaries" class="tag warn-tag">{{ tx("估算边界") }}</span>
                    </li>
                  </ul>
                </div>
                <div v-if="v.render_paths?.whole_scene && !v.render_paths.whole_scene.available" class="block warn-block">
                  <b>{{ tx("整场路径不可用") }}</b>
                  <p class="small">{{ txServer(v.render_paths.whole_scene.reason ?? "") }}</p>
                  <p v-if="v.render_paths.per_shot?.available" class="small">{{ tx("可改走逐镜方案重做。") }}</p>
                </div>
                <div class="block">
                  <b>{{ tx("预计复用（{0}）", [v.reused_items.length]) }}</b>
                  <p class="small">{{ v.reused_items.map(summarizeItem).join(" · ") }}</p>
                </div>
                <div class="block">
                  <b>{{ tx("待生成项（6b 执行）") }}</b>
                  <p class="small">{{ v.pending_outputs.map(summarizeItem).join(" → ") }}</p>
                </div>
              </article>
            </div>

            <div class="actions">
              <span v-if="hasUnresolvedForActive" class="warn-inline" data-testid="exp-unresolved-active">
                {{ tx("此预览有结果待确认的提交，再次点击将沿用原请求 ID 核对/重试。") }}
              </span>
              <button
                class="confirm"
                :disabled="confirming || previewing"
                data-testid="exp-confirm-btn"
                @click="confirmCreate"
              >
                {{ confirming ? tx("创建中…") : hasUnresolvedForActive ? tx("用原请求 ID 核对/重试（¥0.00）") : tx("确认并创建三条独立草案（¥0.00）") }}
              </button>
              <button class="outline" @click="invalidatePreview">{{ tx("放弃当前预览") }}</button>
            </div>
          </section>
        </template>

        <template v-else-if="tab === 'list'">
          <section class="card" data-testid="exp-list-section">
            <p v-if="listError" class="warn" data-testid="exp-list-error">
              {{ listError }}
              <button class="outline" @click="void refreshList('retry')">
                {{ tx("重试刷新") }}
              </button>
            </p>
            <p v-if="!experiments.length" class="muted">{{ tx("尚无已创建的发布实验。") }}</p>
            <div v-else class="list-layout">
              <div class="exp-list">
                <button
                  v-for="item in experiments"
                  :key="item.id"
                  class="exp-item"
                  :class="{ active: selectedExp?.id === item.id }"
                  @click="selectedExp = item"
                >
                  <strong>{{ item.name }}</strong>
                  <span class="small">{{ platformNames[item.platform] ?? item.platform }} · {{ item.account }} · r{{ item.parent_revision }}</span>
                </button>
              </div>
              <div v-if="selectedExp" class="exp-detail">
                <h3 class="font-serif">
                  {{ selectedExp.name }}
                  <span v-if="selectedExp.is_simulated" class="tag sim">{{ tx("模拟") }}</span>
                </h3>
                <p class="meta">
                  {{ tx("实验 ID") }} <code>{{ selectedExp.id }}</code> {{ tx("· 选用修订 r{0} · 来源修订 {1} · 窗口 {2}h · 主指标 {3} · 指标导入{4}", [selectedExp.parent_revision, selectedExp.source_revision ?? tx("未知"), selectedExp.window_hours, metricLabel(selectedExp.primary_metric), importsEnabled ? tx("已开放") : tx("未开放")]) }}
                </p>
                <div class="tree-grid">
                  <article v-for="v in selectedExp.variants" :key="v.label" class="v-card">
                    <h4>{{ v.label }} · {{ txServer(v.title ?? "") }}</h4>
                    <p class="small">{{ tx("分支 {0} · r{1} · 状态 {2}", [v.branch_id, v.branch_revision, variantStatuses[v.status] ?? v.status]) }}</p>
                    <p v-if="v.intentional_changes.length" class="small">
                      {{ tx("改动：{0}", [v.intentional_changes.map(summarizeItem).join(tx("；"))]) }}
                    </p>
                    <p v-if="v.cascade_redos.length" class="small warn-inline">
                      {{ tx("连带：{0}", [v.cascade_redos.map(summarizeItem).join(tx("；"))]) }}
                    </p>
                  </article>
                </div>
                <ExperimentBatch
                  v-if="selectedExp.id"
                  :project-id="projectId"
                  :experiment-id="selectedExp.id"
                  :workspace-id="resolvedWorkspaceId"
                  :user-id="resolvedActorId"
                  :demo="demo"
                />
                <ExperimentPublish
                  v-if="selectedExp.id && !demo"
                  :key="[resolvedWorkspaceId, resolvedActorId, projectId, selectedExp.id].join(':')"
                  :project-id="projectId" :experiment-id="selectedExp.id"
                />
              </div>
            </div>
          </section>
        </template>
      </div>
    </div>
  </dialog>
</template>

<style scoped>
.exp-dialog {
  width: 100vw;
  height: 100dvh;
  max-width: none;
  max-height: none;
  border: 0;
  padding: 0;
  background: theme("colors.neutral.50");
  color: theme("colors.neutral.900");
  font-size: 14px;
  box-sizing: border-box;
}
.exp-shell {
  display: flex;
  flex-direction: column;
  height: 100%;
  overflow: hidden;
}
.exp-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 12px 16px;
  background: theme("colors.white");
  border-bottom: 1px solid theme("colors.neutral.200");
}
.exp-tabs {
  display: flex;
  gap: 6px;
}
.exp-tabs button.active {
  background: theme("colors.blue.700");
  color: theme("colors.white");
  border-color: theme("colors.blue.700");
}
.ml-auto {
  margin-left: auto;
}
.exp-body {
  flex: 1;
  overflow-y: auto;
  overflow-x: hidden;
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.card {
  background: theme("colors.white");
  border: 1px solid theme("colors.neutral.200");
  border-radius: 2px;
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
}
.card h3,
.card h4 {
  margin: 0;
  font-size: 14px;
}
.grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
  gap: 8px;
}
.variant-grid,
.tree-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 10px;
}
.mini-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 6px;
}
.vbox,
.v-card {
  border: 1px solid theme("colors.neutral.300");
  border-radius: 2px;
  padding: 10px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
  word-break: break-word;
}
.v-card.control {
  background: theme("colors.neutral.100");
}
.baseline-box {
  background: theme("colors.blue.50");
  border: 1px solid theme("colors.blue.200");
  border-radius: 2px;
  padding: 8px 10px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  word-break: break-word;
}
.block ul {
  margin: 4px 0 0 18px;
  padding: 0;
}
.warn-block {
  background: theme("colors.amber.50");
  border: 1px solid theme("colors.amber.200");
  border-radius: 2px;
  padding: 6px 8px;
}
label {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: theme("colors.neutral.700");
  min-width: 0;
}
input,
select,
textarea {
  font: inherit;
  border: 1px solid theme("colors.neutral.300");
  border-radius: 2px;
  padding: 6px 8px;
  width: 100%;
  box-sizing: border-box;
  background: theme("colors.white");
}
button {
  font: inherit;
  border: 1px solid theme("colors.neutral.300");
  border-radius: 2px;
  padding: 6px 12px;
  background: theme("colors.white");
  color: theme("colors.neutral.900");
  cursor: pointer;
}
button:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
button.primary {
  background: theme("colors.blue.700");
  border-color: theme("colors.blue.700");
  color: theme("colors.white");
}
button.confirm {
  background: theme("colors.emerald.700");
  border-color: theme("colors.emerald.700");
  color: theme("colors.white");
}
.actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.tag {
  font-size: 11px;
  padding: 2px 6px;
  border-radius: 2px;
  background: theme("colors.neutral.200");
  color: theme("colors.neutral.700");
}
.tag.sim {
  background: theme("colors.amber.100");
  color: theme("colors.amber.800");
}
.tag.warn-tag {
  background: theme("colors.amber.200");
  color: theme("colors.amber.800");
  margin-left: 4px;
}
.err {
  background: theme("colors.rose.50");
  border: 1px solid theme("colors.rose.200");
  color: theme("colors.rose.800");
  padding: 8px 10px;
  border-radius: 2px;
  margin: 0;
}
.ok {
  background: theme("colors.emerald.50");
  border: 1px solid theme("colors.emerald.200");
  color: theme("colors.emerald.800");
  padding: 8px 10px;
  border-radius: 2px;
  margin: 0;
}
.warn {
  background: theme("colors.amber.50");
  border: 1px solid theme("colors.amber.200");
  color: theme("colors.amber.800");
  padding: 6px 8px;
  border-radius: 2px;
  margin: 0;
}
.warn-inline {
  color: theme("colors.amber.800");
  font-size: 12px;
}
.muted,
.meta,
.small {
  color: theme("colors.neutral.600");
  font-size: 12px;
  margin: 0;
}
.list-layout {
  display: grid;
  grid-template-columns: minmax(180px, 240px) minmax(0, 1fr);
  gap: 10px;
}
.exp-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.exp-item {
  text-align: left;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.exp-detail {
  min-width: 0;
}
.exp-item.active {
  border-color: theme("colors.blue.700");
  background: theme("colors.blue.50");
}
@media (max-width: 640px) {
  .list-layout {
    grid-template-columns: minmax(0, 1fr);
  }
  .variant-grid,
  .tree-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
