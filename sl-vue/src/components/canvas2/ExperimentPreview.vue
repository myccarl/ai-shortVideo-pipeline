<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { getActivePinia } from "pinia";
import client from "@/api/client";
import { extractApiError } from "@/api/webApi";
import { useAuthStore } from "@/stores/auth";
import {
  buildExperimentConfirmKey,
  buildExperimentScopePrefix,
  type PendingExperimentConfirm,
} from "./experimentPending";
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
const trafficTypes = ref<OptionItem[]>([]);
const primaryMetrics = ref<OptionItem[]>([]);
const bgmCatalog = ref<BgmTrack[]>([]);
const shots = ref<ShotOption[]>([]);
const experiments = ref<ExperimentPreviewData[]>([]);
const selectedExp = ref<ExperimentPreviewData | null>(null);

const activeBranches = computed(() => props.branches.filter((b) => !b.archived));

const expName = ref("蓝色手冲杯三版发布实验");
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
const hookNarration = ref("手冲总发苦？");
const openingShotId = ref("");
const openingVisual = ref("俯拍蓝色手冲杯，保留首帧光影展示釉面");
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
let previewAbort: AbortController | null = null;
const pendingConfirms = props.pendingConfirms ?? new Map<string, PendingExperimentConfirm>();
const hasUnresolvedForActive = ref(false);
let unmounted = false;

const UNRESOLVED_MSG =
  "结果待确认（网络中断或超时，服务端可能已创建）；已保留原请求 ID，请先核对实验列表或沿用原 ID 重试。";

function getScopePrefix(): string {
  let ws = props.workspaceId || "default";
  let actor = props.actorId || "local";
  const pinia = getActivePinia();
  if (!props.workspaceId && !props.actorId && pinia) {
    try {
      const auth = useAuthStore(pinia);
      if (auth.me?.workspace?.id) ws = auth.me.workspace.id;
      if (auth.me?.user_id || auth.me?.username) actor = auth.me.user_id || auth.me.username;
    } catch {
      // fall back cleanly when store isn't registered
    }
  }
  return buildExperimentScopePrefix(ws, actor, props.projectId);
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
  hasUnresolvedForActive.value = Boolean(
    activeEntry && (activeEntry.state === "unresolved" || activeEntry.state === "submitting"),
  );
  const hasAnyPending = scopeEntries().some(
    (p) => p.state === "unresolved" || (p.state === "submitting" && !confirming.value),
  );
  if (hasAnyPending) {
    if (!unresolvedNotice.value) unresolvedNotice.value = UNRESOLVED_MSG;
  } else {
    unresolvedNotice.value = "";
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

async function refreshList(mode: "init" | "create" | "verify" | "retry"): Promise<boolean> {
  if (props.demo) return true;
  const seq = ++listSeq;
  try {
    const { data } = await client.get(`${root}/experiments`);
    if (unmounted || seq !== listSeq) return false;
    const list: ExperimentPreviewData[] = data.experiments || [];
    experiments.value = list;
    if (!selectedExp.value && list.length) selectedExp.value = list[0];
    listError.value = "";
    // Clear pending records ONLY when their exact request_id is verified present in the fetched list.
    const verifiedIds = new Set(list.map((item) => item.request_id).filter(Boolean));
    if (verifiedIds.size) {
      const prefix = getScopePrefix();
      for (const [k, entry] of pendingConfirms.entries()) {
        if (entry.scope_prefix === prefix && verifiedIds.has(entry.request_id)) {
          pendingConfirms.delete(k);
        }
      }
      syncUnresolvedIndicator();
    }
    return true;
  } catch (e) {
    if (unmounted || seq !== listSeq) return false;
    // Never clear pendingConfirms on list refresh failure — stale lists must not be treated as proof of absence.
    const detail = extractApiError(e);
    if (mode === "verify") {
      listError.value = `本次核对失败，当前列表可能未更新：${detail}`;
    } else if (mode === "create") {
      listError.value = `实验已创建，但刷新列表失败：${detail}`;
    } else {
      listError.value = `刷新列表失败，当前列表可能未更新：${detail}`;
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
  previewing.value = true;
  try {
    const { data } = await client.post(`${root}/experiments/preview`, buildPayload(), {
      signal: controller.signal,
    });
    if (unmounted || seq !== previewSeq) return;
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
  confirming.value = true;
  try {
    const { data } = await client.post(`${root}/experiments`, reqRecord.payload);
    pendingConfirms.delete(confirmKey);
    if (unmounted) {
      props.onBackgroundCreated?.(data.id);
      return;
    }
    // Always record the committed experiment & emit created immediately (never duplicate on list failure).
    if (!experiments.value.some((e) => e.id === data.id)) {
      experiments.value = [data, ...experiments.value];
    }
    const isCurrentPreview = seq === confirmSeq && previewData.value?.preview_hash === reqRecord.preview_hash;
    if (isCurrentPreview) {
      // Cancel any in-flight parallel preview so it cannot restore an already-confirmed preview card.
      if (previewAbort) {
        previewAbort.abort();
        previewAbort = null;
      }
      previewSeq++;
      previewing.value = false;
      previewData.value = null;
      previewDirty.value = false;
      selectedExp.value = data;
      tab.value = "list";
    }
    syncUnresolvedIndicator();
    notice.value = isCurrentPreview
      ? `已创建实验「${data.name}」，生成三条独立草案分支（未渲染、未扣费）。`
      : `先前提交的实验「${data.name}」已创建成功（当前新预览已保留）。`;
    emit("created", data.id);
    await refreshList("create");
  } catch (e: unknown) {
    if (isIndeterminateError(e)) {
      // Network loss, timeout, or 5xx: server may have committed! Keep request_id in scoped registry across unmount.
      reqRecord.state = "unresolved";
      if (!unmounted) {
        unresolvedNotice.value = UNRESOLVED_MSG;
        syncUnresolvedIndicator();
      }
    } else {
      pendingConfirms.delete(confirmKey);
      if (unmounted) return;
      const isCurrentConfirm = seq === confirmSeq && previewData.value?.preview_hash === reqRecord.preview_hash;
      syncUnresolvedIndicator();
      if (isCurrentConfirm) {
        error.value = extractApiError(e);
      } else {
        // Never leak an old confirmation failure into the active new preview's error banner.
        staleError.value = `上次提交未成功：${extractApiError(e)}`;
      }
    }
  } finally {
    if (!unmounted && seq === confirmSeq) confirming.value = false;
  }
}

function summarizeItem(it: DiffItem): string {
  if (it.message) return it.message;
  if (it.label) return it.label;
  if (it.kind === "whole_scene_video") {
    const count = it.members?.length ?? 0;
    return `${it.scene_name ?? "整场"} 整场视频（含 ${count} 镜，估算边界）`;
  }
  if (it.kind === "video") return `镜 ${it.clip_no ?? it.shot_id ?? ""} 视频`;
  if (it.kind === "frame") return `镜 ${it.clip_no ?? it.shot_id ?? ""} 首帧`;
  if (it.kind === "subject") return `商品 ${it.subject_id ?? ""}`;
  if (it.kind === "voice_and_captions") return "原旁白与字幕";
  if (it.kind === "bgm") return `音乐 ${it.filename ?? ""}`;
  if (it.kind === "final") return "原片成片";
  if (it.field === "narration") return `镜 ${it.clip_no ?? ""} 旁白 → 「${String(it.after ?? "")}」`;
  if (it.field === "visual") return `镜 ${it.clip_no ?? ""} 画面 → 「${String(it.after ?? "")}」`;
  if (it.field === "bgm") return `音乐 → ${String((it.after as { filename?: string } | undefined)?.filename ?? "")}`;
  return JSON.stringify(it);
}

onMounted(() => {
  dialog.value?.showModal?.();
  void init();
});

onBeforeUnmount(() => {
  unmounted = true;
  previewSeq++;
  shotSeq++;
  listSeq++;
  if (previewAbort) previewAbort.abort();
});
</script>

<template>
  <dialog ref="dialog" class="exp-dialog" aria-label="发布实验" @cancel.prevent="emit('close')">
    <div class="exp-shell">
      <header class="exp-bar">
        <strong>发布实验（6a）</strong>
        <span class="tag">仅预览与草案 · 不渲染不扣费</span>
        <div class="exp-tabs">
          <button :class="{ active: tab === 'new' }" data-testid="exp-tab-new" @click="tab = 'new'">
            新建与预览
          </button>
          <button :class="{ active: tab === 'list' }" data-testid="exp-tab-list" @click="tab = 'list'">
            已创建（{{ experiments.length }}）
          </button>
        </div>
        <button class="outline ml-auto" data-testid="exp-close-btn" @click="emit('close')">关闭</button>
      </header>

      <div class="exp-body">
        <p v-if="demo" class="warn">只读演示模式下不开放发布实验写入。</p>
        <p v-if="error" class="err" role="alert" data-testid="exp-error">{{ error }}</p>
        <p v-if="unresolvedNotice" class="warn" role="status" data-testid="exp-unresolved-notice">
          {{ unresolvedNotice }}
          <button class="outline" @click="onVerifyList">刷新列表核对</button>
        </p>
        <p v-if="staleError" class="warn" role="status" data-testid="exp-stale-error">{{ staleError }}</p>
        <p v-if="notice" class="ok" role="status" data-testid="exp-notice">{{ notice }}</p>
        <p v-if="loading" class="muted">正在加载本地曲库与实验列表…</p>

        <template v-else-if="tab === 'new' && !demo">
          <section class="card">
            <h3>1. 选择基准原片 R 与观察条件</h3>
            <div class="grid">
              <label>
                实验名称
                <input v-model="expName" data-testid="exp-name-input" maxlength="120" />
              </label>
              <label>
                基准分支 R
                <select v-model="parentBranchId" data-testid="exp-branch-select" @change="onBranchChange">
                  <option v-for="b in activeBranches" :key="b.id" :value="b.id">
                    {{ b.name }}（r{{ b.head }}）
                  </option>
                </select>
              </label>
              <label>
                基准修订号
                <input
                  v-model.number="parentRevision"
                  type="number"
                  min="1"
                  data-testid="exp-revision-input"
                  @change="loadShotsForBranch(parentBranchId, parentRevision)"
                />
              </label>
              <label>
                平台
                <select v-model="platform" data-testid="exp-platform-select">
                  <option v-for="p in platforms" :key="p.value" :value="p.value">{{ p.label }}</option>
                </select>
              </label>
              <label>
                发布账号
                <input v-model="account" data-testid="exp-account-input" maxlength="80" />
              </label>
              <label>
                流量类型
                <select v-model="trafficType" data-testid="exp-traffic-select">
                  <option v-for="t in trafficTypes" :key="t.value" :value="t.value">{{ t.label }}</option>
                </select>
              </label>
              <label>
                观察窗口（小时）
                <input v-model.number="windowHours" type="number" min="24" max="720" data-testid="exp-window-input" />
              </label>
              <label>
                主指标
                <select v-model="primaryMetric" data-testid="exp-metric-select">
                  <option v-for="m in primaryMetrics" :key="m.value" :value="m.value">{{ m.label }}</option>
                </select>
              </label>
            </div>
          </section>

          <section class="card">
            <h3>2. 配置平行三版 A / B / C</h3>
            <div class="variant-grid">
              <div class="vbox">
                <h4>A · 钩子旁白</h4>
                <label>
                  目标镜头
                  <select v-model="hookShotId" data-testid="exp-a-shot">
                    <option v-for="s in shots" :key="s.shot_id" :value="s.shot_id">
                      镜 {{ s.clip_no }}（{{ s.seconds }}s · {{ s.scene_name }}{{ s.whole ? " · 整场" : "" }}）
                    </option>
                  </select>
                </label>
                <label>
                  新旁白
                  <textarea v-model="hookNarration" rows="2" maxlength="500" data-testid="exp-a-narration" />
                </label>
              </div>

              <div class="vbox">
                <h4>B · 开头画面</h4>
                <label>
                  目标镜头
                  <select v-model="openingShotId" data-testid="exp-b-shot">
                    <option v-for="s in shots" :key="s.shot_id" :value="s.shot_id">
                      镜 {{ s.clip_no }}（{{ s.seconds }}s · {{ s.scene_name }}{{ s.whole ? " · 整场" : "" }}）
                    </option>
                  </select>
                </label>
                <label>
                  新画面描述
                  <textarea v-model="openingVisual" rows="2" maxlength="2500" data-testid="exp-b-visual" />
                </label>
              </div>

              <div class="vbox">
                <h4>C · 背景音乐（仅保存意向）</h4>
                <label>
                  本地已授权曲目
                  <select v-model="bgmFilename" data-testid="exp-c-bgm">
                    <option v-for="t in bgmCatalog" :key="t.filename" :value="t.filename" :disabled="!t.authorized">
                      {{ t.filename }}（{{ t.duration_sec }}s · {{ t.license }}）
                    </option>
                  </select>
                </label>
                <div class="mini-grid">
                  <label>
                    音量
                    <input v-model.number="bgmVolume" type="number" min="0.05" max="1" step="0.05" />
                  </label>
                  <label>
                    入点(s)
                    <input v-model.number="bgmInSec" type="number" min="0" step="0.5" />
                  </label>
                  <label>
                    淡入(s)
                    <input v-model.number="bgmFadeIn" type="number" min="0" max="10" step="0.1" />
                  </label>
                  <label>
                    淡出(s)
                    <input v-model.number="bgmFadeOut" type="number" min="0" max="10" step="0.1" />
                  </label>
                </div>
              </div>
            </div>

            <div class="actions">
              <button class="primary" :disabled="previewing || confirming" data-testid="exp-preview-btn" @click="runPreview">
                {{ previewing ? "预览计算中…" : "生成三版差异预览" }}
              </button>
              <button class="outline" @click="emit('close')">取消</button>
              <span v-if="previewDirty" class="warn-inline" data-testid="exp-dirty-hint">
                参数已变更，请重新预览后再确认。
              </span>
            </div>
          </section>

          <section v-if="previewData" class="card" data-testid="exp-preview-result">
            <h3>3. 预览差异与冻结证据（¥0.00）</h3>
            <div class="baseline-box">
              <div>
                <b>R 基准对照</b> · {{ previewData.baseline.branch_name }}（选用修订 r{{
                  previewData.baseline.selected_revision
                }}
                / 来源修订
                {{ previewData.baseline.source_revision ?? "未知" }}）
                <span v-if="previewData.is_simulated" class="tag sim">模拟数据</span>
              </div>
              <div class="meta">
                成片资产 {{ previewData.baseline.final.asset_id }} · SHA-256
                <code>{{ previewData.baseline.final.sha256.slice(0, 12) }}</code> · 转场
                {{ previewData.baseline.final.transition ?? "未知" }} · 规则 {{ previewData.rule_version }} · 摘要
                <code>{{ previewData.preview_hash.slice(0, 12) }}</code>
              </div>
              <div v-if="previewData.baseline.has_unknowns" class="warn" data-testid="exp-unknowns">
                存在 {{ previewData.baseline.unknowns.length }} 项未证实字段，已按未知记录（未用草稿补值）。
              </div>
            </div>

            <div class="tree-grid">
              <article v-if="controlArm" class="v-card control">
                <h4>R · {{ controlArm.title }}</h4>
                <p class="muted">原片对照，不重复生成。</p>
                <p class="small">复用：{{ controlArm.reused_items.map(summarizeItem).join("、") }}</p>
              </article>

              <article v-for="v in draftArms" :key="v.label" class="v-card" :data-testid="`exp-variant-${v.label}`">
                <h4>{{ v.label }} · {{ v.factor_label }}</h4>
                <div class="block">
                  <b>主动改动</b>
                  <ul>
                    <li v-for="(it, idx) in v.intentional_changes" :key="idx">{{ summarizeItem(it) }}</li>
                  </ul>
                </div>
                <div v-if="v.cascade_redos.length" class="block warn-block">
                  <b>连带重做</b>
                  <ul>
                    <li v-for="(it, idx) in v.cascade_redos" :key="idx">
                      {{ summarizeItem(it) }}
                      <span v-if="it.estimated_boundaries" class="tag warn-tag">估算边界</span>
                    </li>
                  </ul>
                </div>
                <div v-if="v.render_paths?.whole_scene && !v.render_paths.whole_scene.available" class="block warn-block">
                  <b>整场路径不可用</b>
                  <p class="small">{{ v.render_paths.whole_scene.reason }}</p>
                  <p v-if="v.render_paths.per_shot?.available" class="small">可改走逐镜方案重做。</p>
                </div>
                <div class="block">
                  <b>预计复用（{{ v.reused_items.length }}）</b>
                  <p class="small">{{ v.reused_items.map(summarizeItem).join(" · ") }}</p>
                </div>
                <div class="block">
                  <b>待生成项（6b 执行）</b>
                  <p class="small">{{ v.pending_outputs.map(summarizeItem).join(" → ") }}</p>
                </div>
              </article>
            </div>

            <div class="actions">
              <span v-if="hasUnresolvedForActive" class="warn-inline" data-testid="exp-unresolved-active">
                此预览有结果待确认的提交，再次点击将沿用原请求 ID 核对/重试。
              </span>
              <button
                class="confirm"
                :disabled="confirming || previewing"
                data-testid="exp-confirm-btn"
                @click="confirmCreate"
              >
                {{ confirming ? "创建中…" : hasUnresolvedForActive ? "用原请求 ID 核对/重试（¥0.00）" : "确认并创建三条独立草案（¥0.00）" }}
              </button>
              <button class="outline" @click="invalidatePreview">放弃当前预览</button>
            </div>
          </section>
        </template>

        <template v-else-if="tab === 'list'">
          <section class="card" data-testid="exp-list-section">
            <p v-if="listError" class="warn" data-testid="exp-list-error">
              {{ listError }}
              <button class="outline" @click="void refreshList('retry')">
                重试刷新
              </button>
            </p>
            <p v-if="!experiments.length" class="muted">尚无已创建的发布实验。</p>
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
                  <span class="small">{{ item.platform }} · {{ item.account }} · r{{ item.parent_revision }}</span>
                </button>
              </div>
              <div v-if="selectedExp" class="exp-detail">
                <h3>
                  {{ selectedExp.name }}
                  <span v-if="selectedExp.is_simulated" class="tag sim">模拟</span>
                </h3>
                <p class="meta">
                  实验 ID <code>{{ selectedExp.id }}</code> · 选用修订 r{{ selectedExp.parent_revision }} · 来源修订
                  {{ selectedExp.source_revision ?? "未知" }} · 窗口 {{ selectedExp.window_hours }}h · 主指标
                  {{ selectedExp.primary_metric }} · 实验导入（6d 前）关闭
                </p>
                <div class="tree-grid">
                  <article v-for="v in selectedExp.variants" :key="v.label" class="v-card">
                    <h4>{{ v.label }} · {{ v.title }}</h4>
                    <p class="small">分支 {{ v.branch_id }} · r{{ v.branch_revision }} · 状态 {{ v.status }}</p>
                    <p v-if="v.intentional_changes.length" class="small">
                      改动：{{ v.intentional_changes.map(summarizeItem).join("；") }}
                    </p>
                    <p v-if="v.cascade_redos.length" class="small warn-inline">
                      连带：{{ v.cascade_redos.map(summarizeItem).join("；") }}
                    </p>
                  </article>
                </div>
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
  background: #f8fafc;
  color: #172033;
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
  background: #ffffff;
  border-bottom: 1px solid #e2e8f0;
}
.exp-tabs {
  display: flex;
  gap: 6px;
}
.exp-tabs button.active {
  background: #1d4ed8;
  color: #ffffff;
  border-color: #1d4ed8;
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
  background: #ffffff;
  border: 1px solid #e2e8f0;
  border-radius: 10px;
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
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  padding: 10px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
  word-break: break-word;
}
.v-card.control {
  background: #f1f5f9;
}
.baseline-box {
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  border-radius: 8px;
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
  background: #fffbeb;
  border: 1px solid #fde68a;
  border-radius: 6px;
  padding: 6px 8px;
}
label {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: #334155;
  min-width: 0;
}
input,
select,
textarea {
  font: inherit;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  padding: 6px 8px;
  width: 100%;
  box-sizing: border-box;
  background: #ffffff;
}
button {
  font: inherit;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  padding: 6px 12px;
  background: #ffffff;
  color: #172033;
  cursor: pointer;
}
button:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
button.primary {
  background: #1d4ed8;
  border-color: #1d4ed8;
  color: #ffffff;
}
button.confirm {
  background: #047857;
  border-color: #047857;
  color: #ffffff;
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
  border-radius: 999px;
  background: #e2e8f0;
  color: #334155;
}
.tag.sim {
  background: #fef3c7;
  color: #92400e;
}
.tag.warn-tag {
  background: #fed7aa;
  color: #9a3412;
  margin-left: 4px;
}
.err {
  background: #fef2f2;
  border: 1px solid #fecaca;
  color: #991b1b;
  padding: 8px 10px;
  border-radius: 6px;
  margin: 0;
}
.ok {
  background: #ecfdf5;
  border: 1px solid #a7f3d0;
  color: #065f46;
  padding: 8px 10px;
  border-radius: 6px;
  margin: 0;
}
.warn {
  background: #fffbeb;
  border: 1px solid #fde68a;
  color: #92400e;
  padding: 6px 8px;
  border-radius: 6px;
  margin: 0;
}
.warn-inline {
  color: #92400e;
  font-size: 12px;
}
.muted,
.meta,
.small {
  color: #475569;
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
.exp-item.active {
  border-color: #1d4ed8;
  background: #eff6ff;
}
@media (max-width: 640px) {
  .list-layout {
    grid-template-columns: 1fr;
  }
  .variant-grid,
  .tree-grid {
    grid-template-columns: 1fr;
  }
}
</style>
