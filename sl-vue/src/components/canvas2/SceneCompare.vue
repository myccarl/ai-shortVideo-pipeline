<script setup lang="ts">
import { tx, txServer } from "@/i18n";
import { formatTime } from "@/utils/time";
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import client from "@/api/client";
import { buildAuthorizedAssetUrl, extractApiError } from "@/api/webApi";
import type { Branch } from "./sceneStudio";

type Scope = "scene" | "final";
type AudioSide = "none" | "left" | "right";
type ChecklistState = "pass" | "issue" | "na";
type ChecklistDraft = ChecklistState | "";
type Choice = "left" | "right" | "neither";

interface ChecklistItem {
  key: string;
  label: string;
  desc: string;
}

interface Segment {
  shot_id: string;
  clip_no: number | null;
  visual: string;
  version?: string;
  planned_start?: number;
  planned_end?: number;
  estimated_start: number;
  estimated_end: number;
  measured_seconds?: number | null;
  asset_id: string | null;
  url: string | null;
  estimated: boolean;
  boundaries_verified: boolean;
}

interface UnverifiedItem {
  order_id: string | null;
  asset_id?: string | null;
  kind: string | null;
  state: string;
  limit_cny: number | null;
  reason: string;
}

interface SideCosts {
  cost_basis: "simulated" | "estimated" | "measured" | "unverified";
  billing_status: string;
  total_cost_verified?: boolean;
  has_unknown_legacy_cost?: boolean;
  paid_cny: number | null;
  known_paid_cny?: number | null;
  additional_risk_cny?: number;
  branch_additional_risk_cny?: number;
  maximum_cny: number | null;
  settled_cny: number | null;
  released_cny: number | null;
  unverified_cny: number | null;
  measured_coverage: number | null;
  simulated_coverage: number | null;
  unverified_items: UnverifiedItem[];
  branch_settled_cny: number | null;
  branch_unverified_cny: number | null;
  branch_reserved_cny: number | null;
  reused_origin_cost_cny: number | null;
  incremental_quote_cny: number | null;
  incremental_quote_basis: string;
  incremental_quote_note: string;
  order_ids: string[];
}

interface SideData {
  branch_id: string;
  branch_name: string;
  branch_head: number;
  meta_version: number;
  archived: boolean;
  revision: number;
  scope: Scope;
  scene_id: string | null;
  mode: string;
  models: string[];
  render_id: string | null;
  asset_ids: string[];
  asset_hashes: string[];
  component_asset_hashes?: string[];
  playable_url: string | null;
  segments: Segment[];
  planned_seconds: number;
  measured_seconds: number | null;
  duration_delta_sec: number | null;
  boundaries_verified: boolean;
  estimated_boundaries: boolean;
  transition: string | null;
  reused_items: { kind: string; label: string }[];
  provenance?: { source: string; traced: boolean; legacy_untraced?: boolean; revision?: number; order_id?: string };
  input_snapshot: {
    input_hash: string | null;
    raw_input_hash?: string | null;
    missing_scene?: boolean;
    shots: {
      shot_id: string;
      clip_no: number;
      visual: string;
      narration: string;
      seconds: number;
      refs: string[];
      source: Record<string, string>;
      selected: string;
    }[];
    subjects: Record<string, string>;
  };
  costs: SideCosts;
  available: boolean;
  playable?: boolean;
  ready: boolean;
  selectable_for_current?: boolean;
  stale_for_current?: boolean;
  planned: Record<string, string[]>;
  errors: { code: string }[];
  unavailable_reason: string;
  fallback_quote: { mode?: string; total_cny?: number; affordable?: boolean; unavailable?: string } | null;
  adoption: {
    is_branch_chosen: boolean;
    is_workbench_adopted: boolean;
    is_in_final: boolean;
  };
}

interface ComparisonPayload {
  scope: Scope;
  scene_id: string | null;
  presentation_id: string;
  comparison_hash: string;
  display_order: { side: "left" | "right"; branch_id: string; revision: number }[];
  left: SideData;
  right: SideData;
  diff: {
    cross_mode: boolean;
    mode_pair: [string, string];
    raw_input_equal?: boolean;
    input_hash_equal: boolean;
    raw_input_diffs?: { shot_id?: string; clip_no?: number; field: string; left: unknown; right: unknown }[];
    input_diffs: { shot_id?: string; clip_no?: number; field: string; left: unknown; right: unknown }[];
    internal_version_diffs?: { shot_id?: string; field: string; left: unknown; right: unknown }[];
    duration_diff_sec: number | null;
    cost_diff_cny: number | null;
    known_cost_diff_cny?: number | null;
    common_asset_hashes: string[];
    excluded_from_4b: boolean;
    auto_approval_eligible: boolean;
  };
}

interface SavedDecision {
  id: number;
  scope: Scope;
  scene_id: string | null;
  left_branch_id: string;
  left_revision: number;
  right_branch_id: string;
  right_revision: number;
  choice: Choice;
  chosen_branch_id: string | null;
  chosen_revision: number | null;
  display_order: { side: string; branch_id: string; revision: number }[];
  checklist: Record<string, ChecklistState>;
  note: string;
  historical_review?: boolean;
  actor: string;
  created_at: string;
}

interface DraftState {
  checklist: Record<string, ChecklistDraft>;
  choice: Choice | "";
  note: string;
  requestId: string;
}

const props = defineProps<{
  projectId: string;
  branches: Branch[];
  scenes: { id: string; name: string }[];
  initialBranchId?: string;
  initialSceneId?: string;
}>();

const emit = defineEmits<{
  close: [];
  adopted: [branchId: string];
}>();

const root = `/api/v1/web/projects/${encodeURIComponent(props.projectId)}`;
const modeLabels: Record<string, string> = {
  per_shot: tx("逐镜接续"),
  whole_scene: tx("整场一次出"),
  mixed: tx("混合"),
  unavailable: tx("不可用"),
};
const basisLabels: Record<string, string> = {
  simulated: tx("离线模拟"),
  estimated: tx("估算"),
  measured: tx("真实实测"),
  unverified: tx("待核实"),
};
const choiceLabels: Record<Choice, string> = {
  left: tx("采用左侧"),
  right: tx("采用右侧"),
  neither: tx("均不采用"),
};
const orderStates: Record<string, string> = {
  unknown: tx("未知"), unverified: tx("待核实"), submitting: tx("提交中"), submitted: tx("已提交"),
  pending: tx("等待回执"), done: tx("已完成"), failed: tx("失败"),
};
const stateLabels: Record<ChecklistState, string> = {
  pass: tx("通过"),
  issue: tx("异常"),
  na: tx("不适用"),
};

const activeBranches = computed(() => props.branches.filter((b) => !b.archived));
const defaultLeft =
  activeBranches.value.find((b) => b.id === props.initialBranchId) || activeBranches.value[0];
const defaultRight =
  activeBranches.value.find((b) => b.id !== defaultLeft?.id) || activeBranches.value[0];

const scope = ref<Scope>("final");
const sceneId = ref(props.initialSceneId || props.scenes[0]?.id || "");
const leftBranchId = ref(defaultLeft?.id || "");
const rightBranchId = ref(defaultRight?.id || "");
const leftRevision = ref<number | undefined>(defaultLeft?.head);
const rightRevision = ref<number | undefined>(defaultRight?.head);

const loading = ref(false);
const submitting = ref(false);
const error = ref("");
const notice = ref("");
const comparison = ref<ComparisonPayload | null>(null);
const checklistItems = ref<ChecklistItem[]>([]);
const decisions = ref<SavedDecision[]>([]);
const currentAdoption = ref<{ branch_id: string; revision: number; name: string } | null>(null);
const reviewPolicy = ref<{
  cross_mode_excluded_from_4b: boolean;
  triggers_auto_approval: boolean;
  native_whole_scene_status: string;
} | null>(null);

// Monotonic sequence guard against stale / overlapping GET responses (issue 6)
let loadSeq = 0;
const loadedKey = ref("");
const selectionKey = computed(() =>
  [
    scope.value,
    scope.value === "scene" ? sceneId.value : "",
    leftBranchId.value,
    leftRevision.value ?? "",
    rightBranchId.value,
    rightRevision.value ?? "",
  ].join("|"),
);
const isDirty = computed(() => Boolean(comparison.value && loadedKey.value && selectionKey.value !== loadedKey.value));

// Per-presentation isolated review drafts (issue 5)
const drafts = new Map<string, DraftState>();
const checklist = ref<Record<string, ChecklistDraft>>({});
const choice = ref<Choice | "">("");
const note = ref("");
const pendingRequestId = ref("");

function emptyChecklist(items: ChecklistItem[]): Record<string, ChecklistDraft> {
  const next: Record<string, ChecklistDraft> = {};
  for (const item of items) next[item.key] = "";
  return next;
}

function saveDraft() {
  const pid = comparison.value?.presentation_id;
  if (!pid) return;
  drafts.set(pid, {
    checklist: { ...checklist.value },
    choice: choice.value,
    note: note.value,
    requestId: pendingRequestId.value,
  });
}

function loadDraft(pid: string | undefined, items: ChecklistItem[]) {
  if (!pid) {
    checklist.value = emptyChecklist(items);
    choice.value = "";
    note.value = "";
    pendingRequestId.value = "";
    return;
  }
  const existing = drafts.get(pid);
  if (existing) {
    checklist.value = { ...emptyChecklist(items), ...existing.checklist };
    choice.value = existing.choice;
    note.value = existing.note;
    pendingRequestId.value = existing.requestId;
  } else {
    checklist.value = emptyChecklist(items);
    choice.value = "";
    note.value = "";
    pendingRequestId.value = "";
  }
}

function setChecklistItem(key: string, val: ChecklistState) {
  checklist.value[key] = val;
  pendingRequestId.value = "";
  saveDraft();
}

function setChoice(val: Choice) {
  choice.value = val;
  pendingRequestId.value = "";
  saveDraft();
}

function onNoteInput() {
  pendingRequestId.value = "";
  saveDraft();
}

// Synchronized playback state
const playing = ref(false);
const currentTime = ref(0);
const audioSide = ref<AudioSide>("none");
const leftVideo = ref<HTMLVideoElement | null>(null);
const rightVideo = ref<HTMLVideoElement | null>(null);
function setVideoRef(idx: number, el: unknown) {
  const node = (el as HTMLVideoElement | null) || null;
  if (idx === 0) leftVideo.value = node;
  else rightVideo.value = node;
}
let rafId: number | null = null;
let lastFrameTs = 0;

function mediaUrl(assetUrl: string | null) {
  return assetUrl ? buildAuthorizedAssetUrl(assetUrl) : "";
}

function money(val: number | null | undefined) {
  if (val == null) return tx("待核实");
  return `¥${val.toFixed(2)}`;
}

function durationText(sec: number | null | undefined) {
  if (sec == null || !Number.isFinite(sec)) return tx("未测");
  return tx("{0}s", [sec.toFixed(2)]);
}

function coverageText(costs: SideCosts) {
  if (costs.measured_coverage == null) return tx("待核实");
  const measuredPct = `${Math.round(costs.measured_coverage * 100)}%`;
  if (costs.cost_basis === "simulated" && costs.simulated_coverage != null) {
    return tx("真实实测 {0}（离线模拟 {1}%）", [measuredPct, Math.round(costs.simulated_coverage * 100)]);
  }
  return tx("真实实测 {0}", [measuredPct]);
}

function branchName(id: string) {
  return txServer(props.branches.find((b) => b.id === id)?.name || "") || id.slice(0, 8);
}

function isSelectable(side: SideData): boolean {
  return side.selectable_for_current ?? Boolean(side.available && side.ready);
}

function canAdoptSide(side: SideData): boolean {
  if (loading.value || submitting.value || isDirty.value) return false;
  // R2 Issue 1: only allow workbench adoption from final-cut comparison with a valid, current final!
  if (side.scope !== "final") return false;
  if (side.archived || side.revision !== side.branch_head) return false;
  if (!side.available || !side.ready) return false;
  if (side.adoption.is_workbench_adopted && side.revision === side.branch_head) return false;
  return true;
}

function sideTotalDuration(side: SideData | undefined): number {
  if (!side || !side.available) return 0;
  if (side.measured_seconds != null && side.measured_seconds > 0) return side.measured_seconds;
  if (side.segments.length) return side.segments[side.segments.length - 1].estimated_end || side.planned_seconds;
  return side.planned_seconds || 0;
}

const leftDuration = computed(() => sideTotalDuration(comparison.value?.left));
const rightDuration = computed(() => sideTotalDuration(comparison.value?.right));
const maxDuration = computed(() => Math.max(leftDuration.value, rightDuration.value, 0));

function activeSegmentFor(side: SideData | undefined, t: number): { seg: Segment | null; localTime: number; ended: boolean } {
  if (!side || !side.available) return { seg: null, localTime: 0, ended: false };
  const total = sideTotalDuration(side);
  const ended = total > 0 && t >= total;
  if (side.scope === "final" || side.mode === "whole_scene") {
    return {
      seg: side.segments[0] ?? null,
      localTime: total > 0 ? Math.min(t, Math.max(0, total - 0.04)) : 0,
      ended,
    };
  }
  if (!side.segments.length) return { seg: null, localTime: 0, ended: false };
  const seg =
    side.segments.find((s) => t >= s.estimated_start && t < s.estimated_end) ||
    side.segments[side.segments.length - 1];
  const segLen = Math.max(0, seg.estimated_end - seg.estimated_start);
  const local = ended ? Math.max(0, segLen - 0.04) : Math.max(0, Math.min(t - seg.estimated_start, segLen));
  return { seg, localTime: local, ended };
}

const leftSeg = computed(() => activeSegmentFor(comparison.value?.left, currentTime.value));
const rightSeg = computed(() => activeSegmentFor(comparison.value?.right, currentTime.value));
const leftSrc = computed(() => {
  const side = comparison.value?.left;
  if (!side || !side.available) return "";
  return mediaUrl(side.scope === "final" ? side.playable_url : leftSeg.value.seg?.url || null);
});
const rightSrc = computed(() => {
  const side = comparison.value?.right;
  if (!side || !side.available) return "";
  return mediaUrl(side.scope === "final" ? side.playable_url : rightSeg.value.seg?.url || null);
});

function syncVideoEl(
  el: HTMLVideoElement | null,
  localTime: number,
  ended: boolean,
  shouldPlay: boolean,
  unmuted: boolean,
) {
  if (!el) return;
  el.playbackRate = 1; // Never stretch playback speed
  el.muted = !unmuted;
  if (Math.abs((el.currentTime || 0) - localTime) > 0.25 || !shouldPlay || ended) {
    try {
      el.currentTime = localTime;
    } catch {
      /* metadata not yet loaded */
    }
  }
  if (shouldPlay && !ended) {
    void el.play().catch(() => undefined);
  } else {
    el.pause();
  }
}

function syncPlayers() {
  syncVideoEl(
    leftVideo.value,
    leftSeg.value.localTime,
    leftSeg.value.ended,
    playing.value,
    audioSide.value === "left",
  );
  syncVideoEl(
    rightVideo.value,
    rightSeg.value.localTime,
    rightSeg.value.ended,
    playing.value,
    audioSide.value === "right",
  );
}

function stopLoop() {
  if (rafId != null) {
    cancelAnimationFrame(rafId);
    rafId = null;
  }
}

function tick(ts: number) {
  if (!playing.value) return;
  if (!lastFrameTs) lastFrameTs = ts;
  const delta = Math.max(0, (ts - lastFrameTs) / 1000);
  lastFrameTs = ts;
  const next = Math.min(maxDuration.value, currentTime.value + delta);
  currentTime.value = next;
  if (maxDuration.value > 0 && next >= maxDuration.value) {
    playing.value = false;
    stopLoop();
  }
  syncPlayers();
  if (playing.value) {
    rafId = requestAnimationFrame(tick);
  }
}

function togglePlay() {
  if (maxDuration.value <= 0) return;
  if (!playing.value && currentTime.value >= maxDuration.value) currentTime.value = 0;
  playing.value = !playing.value;
  if (playing.value) {
    lastFrameTs = 0;
    syncPlayers();
    rafId = requestAnimationFrame(tick);
  } else {
    stopLoop();
    syncPlayers();
  }
}

function restart() {
  currentTime.value = 0;
  playing.value = false;
  stopLoop();
  syncPlayers();
}

function seek(val: number) {
  currentTime.value = Math.max(0, Math.min(maxDuration.value, val));
  lastFrameTs = 0;
  syncPlayers();
}

function setAudio(side: AudioSide) {
  audioSide.value = side;
  syncPlayers();
}

watch([leftSrc, rightSrc], () => {
  syncPlayers();
});

async function load(opts?: { preserveNotice?: boolean; skipSaveDraft?: boolean }) {
  if (!opts?.skipSaveDraft) saveDraft();
  const seq = ++loadSeq;
  const reqKey = selectionKey.value;
  loading.value = true;
  error.value = "";
  if (!opts?.preserveNotice) notice.value = "";
  playing.value = false;
  stopLoop();
  try {
    const params: Record<string, string | number> = { scope: scope.value };
    if (leftBranchId.value && rightBranchId.value) {
      params.left_branch_id = leftBranchId.value;
      params.right_branch_id = rightBranchId.value;
      if (leftRevision.value) params.left_revision = leftRevision.value;
      if (rightRevision.value) params.right_revision = rightRevision.value;
      if (scope.value === "scene" && sceneId.value) params.scene_id = sceneId.value;
    }
    const { data } = await client.get(`${root}/comparisons`, { params });
    if (seq !== loadSeq) return; // Discard stale response (issue 6)
    checklistItems.value = data.checklist_items || [];
    decisions.value = data.decisions || [];
    currentAdoption.value = data.current_adoption || null;
    reviewPolicy.value = data.review_policy || null;
    comparison.value = data.comparison || null;
    loadedKey.value = reqKey;
    currentTime.value = 0;
    loadDraft(comparison.value?.presentation_id, checklistItems.value);
  } catch (e) {
    if (seq !== loadSeq) return;
    comparison.value = null;
    loadedKey.value = "";
    loadDraft(undefined, checklistItems.value);
    error.value = extractApiError(e);
  } finally {
    if (seq === loadSeq) loading.value = false;
  }
}

function swapSides() {
  saveDraft();
  [leftBranchId.value, rightBranchId.value] = [rightBranchId.value, leftBranchId.value];
  [leftRevision.value, rightRevision.value] = [rightRevision.value, leftRevision.value];
  void load();
}

function onBranchChange(side: "left" | "right") {
  const id = side === "left" ? leftBranchId.value : rightBranchId.value;
  const b = props.branches.find((x) => x.id === id);
  if (side === "left") leftRevision.value = b?.head;
  else rightRevision.value = b?.head;
}

const checklistComplete = computed(
  () =>
    checklistItems.value.length > 0 &&
    checklistItems.value.every((item) => {
      const st = checklist.value[item.key];
      return st === "pass" || st === "issue" || st === "na";
    }),
);

const requiresNote = computed(
  () => choice.value === "neither" || Object.values(checklist.value).includes("issue"),
);

const canSubmit = computed(() => {
  if (!comparison.value || loading.value || submitting.value || isDirty.value) return false;
  if (!choice.value || !checklistComplete.value) return false;
  if (choice.value === "left" && !isSelectable(comparison.value.left)) return false;
  if (choice.value === "right" && !isSelectable(comparison.value.right)) return false;
  if (requiresNote.value && !note.value.trim()) return false;
  return true;
});

async function submitDecision() {
  if (!comparison.value || !canSubmit.value || !choice.value) return;
  const c = comparison.value;
  const submittedPid = c.presentation_id;
  submitting.value = true;
  error.value = "";
  notice.value = "";
  try {
    if (!pendingRequestId.value) pendingRequestId.value = crypto.randomUUID();
    saveDraft();
    const { data } = await client.post(`${root}/comparisons/decisions`, {
      request_id: pendingRequestId.value,
      presentation_id: c.presentation_id,
      comparison_hash: c.comparison_hash,
      scope: c.scope,
      scene_id: c.scene_id,
      left_branch_id: c.left.branch_id,
      left_revision: c.left.revision,
      right_branch_id: c.right.branch_id,
      right_revision: c.right.revision,
      choice: choice.value,
      checklist: { ...checklist.value },
      note: note.value.trim(),
      expected_left_head: c.left.branch_head,
      expected_right_head: c.right.branch_head,
      left_asset_ids: c.left.asset_ids,
      right_asset_ids: c.right.asset_ids,
    });
    drafts.delete(submittedPid);
    if (comparison.value?.presentation_id === submittedPid) {
      checklist.value = emptyChecklist(checklistItems.value);
      choice.value = "";
      note.value = "";
      pendingRequestId.value = "";
    }
    notice.value = data.replayed
      ? tx("已幂等返回先前保存的决策记录（未重复写入，费用 ¥0.00）。")
      : tx("已追加保存人工对比决策：{0}（¥0.00 · 未改变工作台成片）。", [choiceLabels[data.choice as Choice]]);
    await load({ preserveNotice: true, skipSaveDraft: true });
  } catch (e) {
    error.value = extractApiError(e);
  } finally {
    submitting.value = false;
  }
}

async function adoptBranch(side: SideData) {
  if (!canAdoptSide(side)) return;
  submitting.value = true;
  error.value = "";
  notice.value = "";
  try {
    await client.post(`${root}/branches/${side.branch_id}/lifecycle`, {
      action: "choose",
      request_id: crypto.randomUUID(),
      revision: side.revision,
      meta_version: side.meta_version,
      ...(side.scope === "final"
        ? { require_valid_final: true, expected_final_asset_id: side.asset_ids[0] }
        : {}),
    });
    notice.value = tx("已免费切换工作台当前方案为「{0}」（修订 {1} · ¥0.00，未重新购买）。", [txServer(side.branch_name), side.revision]);
    emit("adopted", side.branch_id);
    await load({ preserveNotice: true });
  } catch (e) {
    error.value = extractApiError(e);
  } finally {
    submitting.value = false;
  }
}

function diffSummaryText(diff: ComparisonPayload["diff"]): string {
  const rawEqual = diff.raw_input_equal ?? diff.input_hash_equal;
  const rawCount = (diff.raw_input_diffs ?? diff.input_diffs ?? []).length;
  const internalCount = (diff.internal_version_diffs ?? []).length;
  if (!rawEqual) return tx("原始输入存在 {0} 处差异", [rawCount]);
  if (internalCount > 0) return tx("原始输入一致 · {0} 项路径/内部版本差异", [internalCount]);
  return tx("原始输入与产出版本一致");
}

function onKey(e: KeyboardEvent) {
  if ((e.target as Element)?.closest?.("input,textarea,select")) return;
  if (e.key === "Escape") {
    e.stopPropagation();
    emit("close");
  } else if (e.key === " ") {
    e.preventDefault();
    togglePlay();
  } else if (e.key === "Home" || e.key === "0") {
    e.preventDefault();
    restart();
  } else if (e.key === "ArrowLeft") {
    e.preventDefault();
    seek(currentTime.value - 1);
  } else if (e.key === "ArrowRight") {
    e.preventDefault();
    seek(currentTime.value + 1);
  } else if (e.key.toLowerCase() === "l") {
    setAudio("left");
  } else if (e.key.toLowerCase() === "r") {
    setAudio("right");
  } else if (e.key.toLowerCase() === "m") {
    setAudio("none");
  }
}

onMounted(() => {
  window.addEventListener("keydown", onKey, true);
  void load();
});

onBeforeUnmount(() => {
  stopLoop();
  window.removeEventListener("keydown", onKey, true);
});
</script>

<template>
  <section class="compare-overlay" role="dialog" :aria-label="tx('并排对比')" data-testid="scene-compare">
    <header class="cmp-header">
      <div class="cmp-title">
        <strong>{{ tx("A/B 并排对比") }}</strong>
        <span class="pill warn">{{ tx("跨模式对比 · 不进入 4b 一致率 · 不触发 4d 自动通过") }}</span>
        <span class="pill">{{ txServer(reviewPolicy?.native_whole_scene_status || "") || tx("原生整场未实测（离线模拟）") }}</span>
      </div>
      <button type="button" class="outline" @click="emit('close')">{{ tx("关闭（Esc）") }}</button>
    </header>

    <div class="cmp-controls">
      <label>
        {{ tx("对比层级") }}
        <select v-model="scope" data-testid="cmp-scope" @change="load()">
          <option value="scene">{{ tx("场景级") }}</option>
          <option value="final">{{ tx("完整成片级") }}</option>
        </select>
      </label>
      <label v-if="scope === 'scene'">
        {{ tx("场景") }}
        <select v-model="sceneId" data-testid="cmp-scene" @change="load()">
          <option v-for="(s, i) in scenes" :key="s.id" :value="s.id">{{ i + 1 }} · {{ txServer(s.name) }}</option>
        </select>
      </label>
      <label>
        {{ tx("左侧分支") }}
        <select v-model="leftBranchId" data-testid="cmp-left-branch" @change="onBranchChange('left')">
          <option v-for="b in branches" :key="b.id" :value="b.id">
            {{ txServer(b.name) }}{{ b.archived ? tx("（已归档）") : "" }}
          </option>
        </select>
      </label>
      <label class="rev-input">
        {{ tx("左修订") }}
        <input v-model.number="leftRevision" type="number" min="1" data-testid="cmp-left-rev" />
      </label>
      <button type="button" class="outline" :title="tx('交换左右展示顺序')" data-testid="cmp-swap" @click="swapSides">
        {{ tx("⇄ 互换") }}
      </button>
      <label>
        {{ tx("右侧分支") }}
        <select v-model="rightBranchId" data-testid="cmp-right-branch" @change="onBranchChange('right')">
          <option v-for="b in branches" :key="b.id" :value="b.id">
            {{ txServer(b.name) }}{{ b.archived ? tx("（已归档）") : "" }}
          </option>
        </select>
      </label>
      <label class="rev-input">
        {{ tx("右修订") }}
        <input v-model.number="rightRevision" type="number" min="1" data-testid="cmp-right-rev" />
      </label>
      <button type="button" class="primary" data-testid="cmp-load" @click="load()">
        {{ loading ? tx("读取中…") : tx("载入对比") }}
      </button>
    </div>

    <div v-if="isDirty" role="status" class="cmp-dirty">
      {{ tx("筛选条件已变更，请点击「载入对比」刷新后再提交决策或采用方案。") }}
    </div>
    <div v-if="error" role="alert" class="cmp-alert">{{ error }}</div>
    <div v-if="notice" role="status" class="cmp-notice">{{ notice }}</div>

    <div v-if="currentAdoption" class="cmp-adoption">
      {{ tx("工作台当前已采用方案：") }}<strong>{{ txServer(currentAdoption.name) }}</strong> {{ tx("· 修订 {0}", [currentAdoption.revision]) }}
      <span class="muted">{{ tx("（浏览对比无副作用，人工决策与工作台采用相互独立）") }}</span>
    </div>

    <div v-if="comparison" class="cmp-body">
      <div class="transport">
        <button type="button" class="outline" data-testid="cmp-play" @click="togglePlay">
          {{ tx("{0}（空格）", [playing ? tx("暂停") : tx("播放")]) }}
        </button>
        <button type="button" class="outline" data-testid="cmp-restart" @click="restart">{{ tx("回到起点（0）") }}</button>
        <input
          class="scrubber"
          type="range"
          min="0"
          :max="maxDuration || 1"
          step="0.05"
          :value="currentTime"
          :aria-label="tx('同步时间定位')"
          data-testid="cmp-seek"
          @input="seek(Number(($event.target as HTMLInputElement).value))"
        />
        <span class="time-readout" data-testid="cmp-time">
          {{ durationText(currentTime) }} / {{ durationText(maxDuration) }}
        </span>
        <div class="audio-group" role="group" :aria-label="tx('单侧试听')">
          <button type="button" :class="{ active: audioSide === 'none' }" data-testid="cmp-audio-none" @click="setAudio('none')">{{ tx("静音（M）") }}</button>
          <button type="button" :class="{ active: audioSide === 'left' }" data-testid="cmp-audio-left" @click="setAudio('left')">{{ tx("听左侧（L）") }}</button>
          <button type="button" :class="{ active: audioSide === 'right' }" data-testid="cmp-audio-right" @click="setAudio('right')">{{ tx("听右侧（R）") }}</button>
        </div>
      </div>

      <div class="cmp-grid">
        <article
          v-for="(side, idx) in [comparison.left, comparison.right]"
          :key="idx + ':' + side.branch_id + ':' + side.revision"
          class="side-card"
          :data-testid="idx === 0 ? 'cmp-side-left' : 'cmp-side-right'"
        >
          <div class="side-head">
            <div>
              <strong>{{ idx === 0 ? tx("左侧") : tx("右侧") }} · {{ txServer(side.branch_name) }}</strong>
              <span class="muted"> {{ tx("修订 {0} / 最新 {1}", [side.revision, side.branch_head]) }}</span>
            </div>
            <div class="badges">
              <span class="pill">{{ modeLabels[side.mode] || side.mode }}</span>
              <span v-if="side.stale_for_current" class="pill warn">{{ tx("旧片 · 未包含当前修订变更") }}</span>
              <span v-if="side.adoption.is_workbench_adopted" class="pill ok">{{ tx("工作台已采用") }}</span>
              <span v-else-if="side.adoption.is_in_final" class="pill">{{ tx("已入当前成片") }}</span>
              <span v-else class="pill muted-pill">{{ tx("仅预览") }}</span>
              <span v-if="side.costs.cost_basis === 'unverified'" class="pill warn">{{ tx("待核实") }}</span>
              <span v-else-if="side.costs.cost_basis === 'simulated'" class="pill sim">{{ tx("离线模拟") }}</span>
              <span v-else class="pill">{{ basisLabels[side.costs.cost_basis] }}</span>
            </div>
          </div>

          <div class="player-box">
            <template v-if="side.available && (idx === 0 ? leftSrc : rightSrc)">
              <video
                v-if="idx === 0"
                :ref="(el) => setVideoRef(0, el)"
                :src="leftSrc"
                playsinline
                preload="auto"
                :muted="audioSide !== 'left'"
                data-testid="cmp-video-left"
              />
              <video
                v-else
                :ref="(el) => setVideoRef(1, el)"
                :src="rightSrc"
                playsinline
                preload="auto"
                :muted="audioSide !== 'right'"
                data-testid="cmp-video-right"
              />
              <span
                v-if="(idx === 0 ? leftSeg : rightSeg).ended"
                class="hold-badge"
                :data-testid="idx === 0 ? 'cmp-hold-left' : 'cmp-hold-right'"
              >
                {{ tx("已播完 · 停在末帧（不变速拉伸）") }}
              </span>
            </template>
            <div v-else class="unavailable-box">
              <strong>{{ tx("当前不可用") }}</strong>
              <p>{{ txServer(side.unavailable_reason || "") || tx("素材缺失或未合成") }}</p>
              <p v-if="side.fallback_quote?.total_cny != null" class="muted">
                {{ tx("逐镜替代参考报价（仅只读报价，禁止自动购买）：{0}", [money(side.fallback_quote.total_cny)]) }}
              </p>
              <p v-else-if="side.fallback_quote?.unavailable" class="muted">
                {{ tx("替代报价暂不可用：{0}", [txServer(side.fallback_quote.unavailable)]) }}
              </p>
            </div>
          </div>

          <div v-if="side.segments.length" class="seg-strip">
            <div
              v-for="seg in side.segments"
              :key="seg.shot_id"
              class="seg-chip"
              :class="{ est: seg.estimated }"
            >
              {{ tx("镜{0} {1}–{2}s", [seg.clip_no ?? "?", seg.estimated_start.toFixed(1), seg.estimated_end.toFixed(1)]) }}
              <span>{{ seg.estimated ? tx("估算边界") : tx("独立视频") }}</span>
            </div>
            <p v-if="side.estimated_boundaries" class="est-note">
              {{ tx("注意：整场内部镜头边界为估算值，不是独立视频文件，也不可作为精确裁切点。") }}
            </p>
          </div>

          <dl class="meta-grid">
            <div><dt>{{ tx("实际版本") }}</dt><dd>{{ side.render_id ? side.render_id.slice(0, 12) : tx("无") }}</dd></div>
            <div><dt>{{ tx("模型") }}</dt><dd>{{ side.models.length ? side.models.join(" / ") : tx("未记录") }}</dd></div>
            <div><dt>{{ tx("计划时长") }}</dt><dd>{{ durationText(side.planned_seconds) }}</dd></div>
            <div>
              <dt>{{ tx("实测时长") }}</dt>
              <dd>
                {{ durationText(side.measured_seconds) }}
                <span v-if="side.duration_delta_sec" class="muted">{{ tx("（偏差 {0}{1}s）", [side.duration_delta_sec > 0 ? "+" : "", side.duration_delta_sec]) }}</span>
              </dd>
            </div>
            <div>
              <dt>{{ tx("已付总成本") }}</dt>
              <dd :class="{ 'warn-text': side.costs.paid_cny == null }">
                {{ money(side.costs.paid_cny) }}
                <span v-if="side.costs.has_unknown_legacy_cost && side.costs.known_paid_cny != null" class="muted">
                  {{ tx("（已知小计 {0} + 未知历史费用）", [money(side.costs.known_paid_cny)]) }}
                </span>
              </dd>
            </div>
            <div>
              <dt>{{ tx("增量报价") }}</dt>
              <dd>
                {{ money(side.costs.incremental_quote_cny) }}
                <span class="muted">{{ tx("（{0}）", [basisLabels[side.costs.incremental_quote_basis] || side.costs.incremental_quote_basis]) }}</span>
              </dd>
            </div>
            <div><dt>{{ tx("确认最高金额") }}</dt><dd>{{ money(side.costs.maximum_cny) }}</dd></div>
            <div>
              <dt>{{ tx("结算") }}</dt>
              <dd>
                {{ tx("已结算 {0} · 释放 {1} · 待核实", [money(side.costs.settled_cny), money(side.costs.released_cny)]) }}
                <span :class="{ 'warn-text': side.costs.unverified_cny == null || (side.costs.unverified_cny ?? 0) > 0 }">
                  {{ money(side.costs.unverified_cny) }}
                </span>
                <span v-if="side.costs.additional_risk_cny" class="warn-text">
                  {{ tx("· 历史额外风险 {0} 待核实", [money(side.costs.additional_risk_cny)]) }}
                </span>
              </dd>
            </div>
            <div class="span-2"><dt>{{ tx("用量实测覆盖率") }}</dt><dd>{{ coverageText(side.costs) }}</dd></div>
            <div class="span-2">
              <dt>{{ tx("分支累计") }}</dt>
              <dd>
                {{ tx("已结算 {0} · 预留 {1} · 待核实 {2}", [money(side.costs.branch_settled_cny), money(side.costs.branch_reserved_cny), money(side.costs.branch_unverified_cny)]) }}
                <span v-if="side.costs.branch_additional_risk_cny" class="warn-text">
                  {{ tx("· 历史额外风险 {0}", [money(side.costs.branch_additional_risk_cny)]) }}
                </span>
                <span v-if="side.costs.reused_origin_cost_cny"> {{ tx("· 跨分支复用来源成本 {0}", [money(side.costs.reused_origin_cost_cny)]) }}</span>
              </dd>
            </div>
          </dl>

          <div v-if="side.reused_items.length" class="sub-box">
            <strong>{{ tx("复用项") }}</strong>
            <ul>
              <li v-for="(r, ri) in side.reused_items" :key="ri">{{ txServer(r.label ?? "") }}</li>
            </ul>
          </div>

          <div v-if="side.costs.unverified_items.length" class="sub-box warn-box">
            <strong>{{ tx("未核实项（不会显示为 ¥0.00）") }}</strong>
            <ul>
              <li v-for="(u, ui) in side.costs.unverified_items" :key="ui">
                {{ tx("{0} · 状态 {1}", [txServer(u.reason), orderStates[u.state] ?? u.state]) }}
                <span v-if="u.limit_cny != null"> {{ tx("· 上限 {0}", [money(u.limit_cny)]) }}</span>
              </li>
            </ul>
          </div>

          <details class="sub-box">
            <summary>
              {{ tx("成片/素材实际输入快照 · {0}", [(side.input_snapshot.raw_input_hash || side.input_snapshot.input_hash)?.slice(0, 12) || tx("无")]) }}
              <span v-if="side.provenance?.traced && side.provenance.revision != null" class="muted">{{ tx("（溯源修订 r{0}）", [side.provenance.revision]) }}</span>
            </summary>
            <p v-for="s in side.input_snapshot.shots" :key="s.shot_id" class="snap-line">
              {{ tx("镜{0}（{1}s · v{2}）：{3}", [s.clip_no, s.seconds, s.selected, s.visual ?? tx("未知（无订单回执且与草稿不符）")]) }}
              <span v-if="s.narration" class="muted">{{ tx("｜旁白：{0}", [s.narration]) }}</span>
              <span v-else-if="s.narration === null" class="muted">{{ tx("｜旁白：未知") }}</span>
            </p>
          </details>

          <p v-if="!side.archived && side.revision !== side.branch_head" class="hist-warn">
            {{ tx("正在查看历史修订 r{0}（分支最新 r{1}），禁止静默采用最新版本；请切到最新修订核对或从该修订派生分支。", [side.revision, side.branch_head]) }}
          </p>
          <p v-else-if="side.scope === 'scene' && !side.archived" class="muted">
            {{ tx("场景级仅用于核对本场效果与费用；如需设为工作台当前方案，请切换至「完整成片级」确认整片有效后免费采用。") }}
          </p>
          <button
            v-else-if="side.scope === 'final' && !side.archived && (!side.adoption.is_workbench_adopted || side.revision !== side.branch_head)"
            type="button"
            class="outline"
            :disabled="!canAdoptSide(side)"
            :data-testid="idx === 0 ? 'cmp-adopt-left' : 'cmp-adopt-right'"
            @click="adoptBranch(side)"
          >
            {{ tx("免费设为工作台当前方案（{0} · ¥0.00）", [txServer(side.branch_name)]) }}
          </button>
        </article>
      </div>

      <section class="diff-strip">
        <strong>{{ tx("差异摘要") }}</strong>
        <span>{{ comparison.diff.cross_mode ? tx("跨渲染方式对比") : tx("同渲染方式对比") }}</span>
        <span data-testid="cmp-diff-summary">{{ diffSummaryText(comparison.diff) }}</span>
        <span>{{ tx("时长差：{0}", [comparison.diff.duration_diff_sec != null ? tx("{0}s", [(comparison.diff.duration_diff_sec > 0 ? "+" : "") + comparison.diff.duration_diff_sec]) : tx("无法比较")]) }}</span>
        <span>
          {{ tx("成本差：{0}", [comparison.diff.cost_diff_cny != null ? `${comparison.diff.cost_diff_cny > 0 ? "+" : ""}${money(comparison.diff.cost_diff_cny)}` : tx("无法比较（含待核实项）")]) }}
          <span v-if="comparison.diff.cost_diff_cny == null && comparison.diff.known_cost_diff_cny != null" class="muted">
            {{ tx("（已知小计差 {0}{1}，不含未知历史费用）", [comparison.diff.known_cost_diff_cny > 0 ? "+" : "", money(comparison.diff.known_cost_diff_cny)]) }}
          </span>
        </span>
        <span>{{ tx("共同复用素材：{0} 项", [comparison.diff.common_asset_hashes.length]) }}</span>
      </section>

      <section class="decision-box">
        <h3 class="font-serif">{{ tx("人工逐项核对与决策（追加记录 · 初始待核对）") }}</h3>
        <div class="checklist-grid">
          <div v-for="item in checklistItems" :key="item.key" class="chk-row">
            <div>
              <strong>{{ txServer(item.label ?? "") }}</strong>
              <small>{{ txServer(item.desc ?? "") }}</small>
            </div>
            <div class="chk-btns">
              <button
                v-for="st in (['pass', 'issue', 'na'] as ChecklistState[])"
                :key="st"
                type="button"
                :class="{ active: checklist[item.key] === st, issue: st === 'issue' && checklist[item.key] === st }"
                :data-testid="`chk-${item.key}-${st}`"
                @click="setChecklistItem(item.key, st)"
              >
                {{ stateLabels[st] }}
              </button>
            </div>
          </div>
        </div>

        <div class="choice-row">
          <button
            type="button"
            :class="{ selected: choice === 'left' }"
            :disabled="!isSelectable(comparison.left) || loading || isDirty"
            data-testid="cmp-choose-left"
            @click="setChoice('left')"
          >
            {{ tx("采用左侧（{0}）", [txServer(comparison.left.branch_name)]) }}
          </button>
          <button
            type="button"
            :class="{ selected: choice === 'right' }"
            :disabled="!isSelectable(comparison.right) || loading || isDirty"
            data-testid="cmp-choose-right"
            @click="setChoice('right')"
          >
            {{ tx("采用右侧（{0}）", [txServer(comparison.right.branch_name)]) }}
          </button>
          <button
            type="button"
            :class="{ selected: choice === 'neither' }"
            :disabled="loading || isDirty"
            data-testid="cmp-choose-neither"
            @click="setChoice('neither')"
          >
            {{ tx("均不采用") }}
          </button>
        </div>

        <label>
          {{ tx("异常说明 / 人工备注{0}", [requiresNote ? tx("（必填）") : tx("（可选）")]) }}
          <textarea
            v-model="note"
            maxlength="2000"
            :placeholder="tx('记录商品误差、动作错序、边界问题或选择理由')"
            data-testid="cmp-note"
            @input="onNoteInput"
          />
        </label>

        <div class="submit-row">
          <button type="button" class="primary" :disabled="!canSubmit" data-testid="cmp-submit" @click="submitDecision">
            {{ submitting ? tx("保存中…") : tx("保存人工对比决策（¥0.00）") }}
          </button>
          <span class="muted">
            {{ tx("{0} 决策追加保存，区分于预览与工作台采用；如需重合成须另行报价确认。", [checklistComplete ? tx("核对项已全部选择。") : tx("请先逐项完成全部 7 项人工核对。")]) }}
          </span>
        </div>
      </section>
    </div>

    <details v-if="decisions.length" class="history-box">
      <summary>{{ tx("历史对比决策记录（{0} 条 · 只读追加 · 未计入 4b/4d）", [decisions.length]) }}</summary>
      <article v-for="d in decisions" :key="d.id" class="hist-row">
        <strong>#{{ d.id }} · {{ d.scope === "scene" ? tx("场景") : tx("成片") }} · {{ choiceLabels[d.choice] }}</strong>
        <span v-if="d.historical_review" class="pill warn">{{ tx("历史点评") }}</span>
        <span>
          {{ tx("左 {0} r{1} / 右 {2} r{3}", [branchName(d.left_branch_id), d.left_revision, branchName(d.right_branch_id), d.right_revision]) }}
        </span>
        <span v-if="d.note" class="muted">{{ tx("说明：{0}", [d.note]) }}</span>
        <small>{{ d.actor }} · {{ formatTime(d.created_at, { includeDate: true }) }}</small>
      </article>
    </details>
  </section>
</template>

<style scoped>
.compare-overlay {
  position: fixed;
  inset: 0;
  z-index: 40;
  background: theme("colors.neutral.50");
  color: theme("colors.neutral.900");
  overflow: auto;
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 12px 16px 32px;
  font-size: 13px;
}
.cmp-header, .cmp-controls, .transport, .side-head, .choice-row, .submit-row, .diff-strip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.cmp-header { justify-content: space-between; border-bottom: 1px solid theme("colors.neutral.200"); padding-bottom: 10px; }
.cmp-title { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.cmp-title strong { font-size: 16px; }
.cmp-controls label { display: flex; flex-direction: column; gap: 3px; font-size: 12px; color: theme("colors.neutral.600"); }
.cmp-controls select, .cmp-controls input { border: 1px solid theme("colors.neutral.300"); border-radius: 2px; padding: 5px 8px; background: theme("colors.white"); font-size: 13px; }
.rev-input input { width: 70px; }
.cmp-dirty { background: theme("colors.amber.100"); color: theme("colors.amber.800"); border: 1px solid theme("colors.amber.500"); padding: 8px 12px; border-radius: 2px; }
.cmp-alert { background: theme("colors.amber.50"); color: theme("colors.amber.800"); border: 1px solid theme("colors.amber.300"); padding: 8px 12px; border-radius: 2px; }
.cmp-notice { background: theme("colors.emerald.50"); color: theme("colors.emerald.800"); border: 1px solid theme("colors.emerald.300"); padding: 8px 12px; border-radius: 2px; }
.cmp-adoption { font-size: 12px; background: theme("colors.white"); border: 1px solid theme("colors.neutral.200"); padding: 6px 10px; border-radius: 2px; }
.transport { background: theme("colors.white"); border: 1px solid theme("colors.neutral.200"); padding: 8px 12px; border-radius: 2px; position: sticky; top: 0; z-index: 5; }
.scrubber { flex: 1; min-width: 140px; }
.time-readout { font-variant-numeric: tabular-nums; font-size: 12px; color: theme("colors.neutral.700"); }
.audio-group { display: flex; gap: 4px; }
.audio-group button, .chk-btns button, .choice-row button { border: 1px solid theme("colors.neutral.300"); border-radius: 2px; padding: 4px 8px; background: theme("colors.white"); cursor: pointer; }
.audio-group button.active, .chk-btns button.active { background: theme("colors.blue.700"); color: theme("colors.white"); border-color: theme("colors.blue.700"); }
.chk-btns button.issue { background: theme("colors.rose.700"); color: theme("colors.white"); border-color: theme("colors.rose.700"); }
.choice-row button.selected { background: theme("colors.neutral.900"); color: theme("colors.white"); border-color: theme("colors.neutral.900"); }
.cmp-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
@media (max-width: 760px) { .cmp-grid { grid-template-columns: 1fr; } }
.side-card { background: theme("colors.white"); border: 1px solid theme("colors.neutral.200"); border-radius: 2px; padding: 12px; display: grid; gap: 10px; align-content: start; }
.side-head { justify-content: space-between; }
.badges { display: flex; flex-wrap: wrap; gap: 4px; }
.pill { font-size: 11px; padding: 2px 7px; border-radius: 2px; background: theme("colors.neutral.200"); color: theme("colors.neutral.800"); }
.pill.ok { background: theme("colors.emerald.100"); color: theme("colors.emerald.800"); }
.pill.warn { background: theme("colors.amber.100"); color: theme("colors.amber.800"); }
.pill.sim { background: theme("colors.blue.100"); color: theme("colors.blue.800"); }
.muted-pill { background: theme("colors.neutral.100"); color: theme("colors.neutral.500"); }
.player-box { position: relative; background: theme("colors.neutral.950"); border-radius: 2px; overflow: hidden; aspect-ratio: 9 / 16; max-height: 360px; display: flex; align-items: center; justify-content: center; width: 100%; }
.player-box video { width: 100%; height: 100%; object-fit: contain; }
.hold-badge { position: absolute; bottom: 8px; left: 8px; right: 8px; text-align: center; background: rgba(15, 23, 42, 0.85); color: theme("colors.amber.200"); padding: 4px 8px; border-radius: 2px; font-size: 12px; }
.unavailable-box { padding: 16px; color: theme("colors.neutral.50"); text-align: center; display: grid; gap: 6px; }
.seg-strip { display: flex; flex-wrap: wrap; gap: 4px; }
.seg-chip { font-size: 11px; padding: 2px 6px; border-radius: 2px; background: theme("colors.blue.50"); border: 1px solid theme("colors.blue.200"); color: theme("colors.neutral.900"); }
.seg-chip.est { background: theme("colors.amber.50"); border: 1px dashed theme("colors.amber.500"); color: theme("colors.amber.800"); }
.est-note { width: 100%; font-size: 11px; color: theme("colors.amber.800"); margin: 2px 0 0; }
.meta-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px 10px; margin: 0; font-size: 12px; }
.meta-grid .span-2 { grid-column: span 2; }
.meta-grid dt { color: theme("colors.neutral.500"); }
.meta-grid dd { margin: 0; color: theme("colors.neutral.900"); font-weight: 500; overflow-wrap: anywhere; }
.warn-text { color: theme("colors.amber.700"); font-weight: 600; }
.hist-warn { background: theme("colors.amber.50"); border: 1px solid theme("colors.amber.300"); color: theme("colors.amber.800"); padding: 6px 10px; border-radius: 2px; font-size: 12px; margin: 0; }
.sub-box { background: theme("colors.neutral.50"); border: 1px solid theme("colors.neutral.200"); border-radius: 2px; padding: 8px 10px; font-size: 12px; }
.sub-box ul { margin: 4px 0 0; padding-left: 16px; }
.warn-box { background: theme("colors.amber.50"); border-color: theme("colors.amber.300"); color: theme("colors.amber.900"); }
.snap-line { margin: 4px 0 0; }
.diff-strip { background: theme("colors.white"); border: 1px solid theme("colors.neutral.200"); padding: 8px 12px; border-radius: 2px; justify-content: space-between; font-size: 12px; }
.decision-box { background: theme("colors.white"); border: 1px solid theme("colors.neutral.200"); border-radius: 2px; padding: 12px; display: grid; gap: 10px; }
.decision-box h3 { margin: 0; font-size: 14px; }
.checklist-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 8px; }
.chk-row { display: flex; justify-content: space-between; align-items: center; gap: 8px; border: 1px solid theme("colors.neutral.200"); border-radius: 2px; padding: 6px 8px; }
.chk-row small { display: block; color: theme("colors.neutral.500"); font-size: 11px; }
.chk-btns { display: flex; gap: 3px; flex-shrink: 0; }
textarea { width: 100%; min-height: 64px; border: 1px solid theme("colors.neutral.300"); border-radius: 2px; padding: 8px; margin-top: 4px; font-size: 13px; }
.history-box { background: theme("colors.white"); border: 1px solid theme("colors.neutral.200"); border-radius: 2px; padding: 10px 12px; }
.hist-row { display: flex; flex-wrap: wrap; gap: 8px; border-top: 1px solid theme("colors.neutral.100"); padding: 6px 0; font-size: 12px; }
button.primary { background: theme("colors.blue.700"); color: theme("colors.white"); border: 0; border-radius: 2px; padding: 6px 12px; cursor: pointer; }
button.outline { background: theme("colors.white"); color: theme("colors.neutral.700"); border: 1px solid theme("colors.neutral.300"); border-radius: 2px; padding: 6px 10px; cursor: pointer; }
button:disabled { opacity: 0.5; cursor: default; }
.muted { color: theme("colors.neutral.500"); font-weight: 400; }
</style>
