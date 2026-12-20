<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from "vue";
import { getApprovals, inspectApproval, inspectionMedia, saveApproval,
  type Stage, type ApprovalReport, type AuditRow, type Mode, type Settings, type Verdict } from "@/api/approval";
import { extractApiError } from "@/api/webApi";
import type { Workspace } from "@/types/account";

const props = defineProps<{ workspaces: Workspace[] }>();
const ws = ref(props.workspaces[0]?.id ?? "");
const stage = ref<Stage>("frame");
const report = ref<ApprovalReport>();
const form = ref<Settings>();
const calibrated = ref(false);
const sampled = ref(false);
const busy = ref(false);
const saving = ref(false);
const error = ref("");
const selected = ref<AuditRow>();
const media = ref<string[]>([]);
const note = ref("");
const modes = { off: "已关闭", observe: "仅观察", auto: "自动通过", paused: "已暂停" };
const kinds: Record<string, string> = {
  observe: "观察", policy: "策略变更", pass: "自动通过", pause: "暂停", manual: "交回人工",
  retry: "申请补拍", accepted: "复核通过", mismatch: "严重商品错配", rejected: "需改选",
  override: "人工改选", veto: "禁止自动选择", allow: "允许自动选择", intent: "准备选用",
};
const stats = computed(() => report.value?.evidence);
const pct = (v: number | null) => v == null ? "暂无样本" : Number((v * 100).toFixed(2)) + "%";
const ci = (v: number[] | null) => v?.map(pct).join(" – ") || "—";
let seq = 0;
let mediaSeq = 0;
function close() {
  ++mediaSeq;
  selected.value = undefined;
  media.value.forEach(url => URL.revokeObjectURL(url));
  media.value = [];
  note.value = "";
}
onUnmounted(close);
async function load(page = 1) {
  const id = ++seq;
  close();
  busy.value = true;
  error.value = "";
  report.value = undefined;
  calibrated.value = false;
  try {
    const data = await getApprovals(ws.value, stage.value, page, sampled.value);
    if (id !== seq) return;
    report.value = data;
    form.value = { ...data.policy.settings };
  } catch (e) {
    if (id === seq) error.value = extractApiError(e, "未能读取策略");
  } finally {
    if (id === seq) busy.value = false;
  }
}
watch([ws, stage, sampled], () => load(), { immediate: true });
watch(form, () => { calibrated.value = false; }, { deep: true });

async function update(task: () => Promise<unknown>) {
  if (busy.value) return;
  saving.value = true;
  busy.value = true;
  error.value = "";
  try {
    await task();
    await load();
  } catch (e) {
    error.value = extractApiError(e, "保存失败，请刷新");
  } finally {
    busy.value = false;
    saving.value = false;
  }
}
function save(mode: Mode) {
  if (!report.value || !form.value) return;
  const policy = report.value.policy;
  const settings = mode === "off" ? policy.settings : form.value;
  return update(() => saveApproval(ws.value, stage.value,
    { ...settings, revision: policy.revision, calibrated: calibrated.value, mode }));
}
async function open(row: AuditRow) {
  close();
  const id = mediaSeq;
  selected.value = row;
  error.value = "";
  try {
    for (let i = -1; i < (row.details.refs?.length ?? 0); ++i) {
      const url = await inspectionMedia(ws.value, stage.value, row.id, i < 0 ? undefined : i);
      if (id !== mediaSeq) { URL.revokeObjectURL(url); return; }
      media.value.push(url);
    }
  } catch (e) {
    if (id === mediaSeq) error.value = extractApiError(e, "素材不可用，请核查项目");
  }
}
function inspect(id: number, result: Verdict) {
  return update(() => inspectApproval(ws.value, stage.value, id, result, note.value.trim()));
}
</script>

<template>
  <section class="rounded-2xl bg-white border border-neutral-200 p-4 sm:p-5 space-y-4 text-sm" data-testid="approval">
    <header class="flex gap-2 items-center flex-wrap">
      <h2 class="font-semibold text-base mr-auto">自动通过与抽检</h2>
      <select v-model="ws" aria-label="策略工作区" :disabled="saving" class="max-w-full">
        <option v-for="w in workspaces" :key="w.id" :value="w.id">{{ w.name }}</option>
      </select>
      <select v-model="stage" aria-label="策略环节" :disabled="saving">
        <option value="frame">商品首帧</option><option value="video">重拍视频</option>
      </select>
      <button :disabled="busy" @click="load()">刷新</button>
    </header>
    <p v-if="error" role="alert" class="text-rose-700">{{ error }}</p>
    <p v-if="busy" role="status">正在核对策略…</p>
    <template v-if="report && form && stats">
      <div class="bg-slate-50 rounded-xl p-3 space-y-2">
        <div class="flex flex-wrap gap-2 items-center">
          <strong :class="report.policy.mode === 'auto' ? 'text-emerald-700' : 'text-slate-800'">{{ modes[report.policy.mode] }}</strong>
          <span class="text-rose-700">{{ report.policy.reason }}</span>
          <span class="text-xs text-neutral-500 break-all">{{ report.target.model }} · {{ report.target.reviewer }} · {{ report.target.rule }}</span>
        </div>
        <div class="grid sm:grid-cols-3 gap-3 text-xs">
          <div>近 30 天有效盲选 <strong>{{ stats.samples }} / 100</strong><p>只计同模型、同规则的人工采用</p></div>
          <div>首选一致率 <strong>{{ pct(stats.agreement) }}</strong> · 要求 ≥ 85%<p>95% 置信区间 {{ ci(stats.agreement_ci) }}</p></div>
          <div>推荐覆盖率 <strong>{{ pct(stats.coverage) }}</strong> · 要求 ≥ 90%<p>95% 置信区间 {{ ci(stats.coverage_ci) }}</p></div>
        </div>
      </div>
      <p class="text-xs text-neutral-600">观察只记录判断。达标后仍需管理员确认，视频单独统计。自动选用不启动下一镜或发布成片。</p>
      <div class="grid grid-cols-2 sm:grid-cols-4 gap-2">
        <label>最低总分<input type="number" min="1" max="100" v-model.number="form.min_score" /></label>
        <label>最低领先分<input type="number" min="1" max="100" v-model.number="form.min_margin" /></label>
        <label>候选数上限<input type="number" min="2" max="4" v-model.number="form.max_candidates" /></label>
        <label>抽检比例 %<input type="number" min="10" max="100" v-model.number="form.sample_percent" /></label>
      </div>
      <div class="flex flex-wrap gap-3 items-center">
        <label><input type="checkbox" v-model="form.retry_enabled" /> 低分额外生成一轮，须用户另行确认</label>
        <label v-if="form.retry_enabled">每批额外上限 ¥<input type="number" min="0" step="0.01" v-model.number="form.extra_limit_cny" /></label>
      </div>
      <label v-if="stats.ready" class="block"><input type="checkbox" v-model="calibrated" /> 已观察并校准当前阈值，确认试点</label>
      <p v-else class="text-amber-800 text-xs">试点条件未满足，可先观察并收集盲选样本。</p>
      <div class="flex flex-wrap gap-2">
        <button :disabled="busy || report.policy.mode === 'off'" @click="save('off')">关闭并恢复人工</button>
        <button :disabled="busy" @click="save('observe')">保存为观察模式</button>
        <button class="bg-blue-700 text-white" :disabled="busy || !stats.ready || !calibrated || !['observe','auto'].includes(report.policy.mode)"
          @click="save('auto')">启用自动通过</button>
      </div>
      <div class="border-t pt-3 flex flex-wrap gap-2 items-center">
        <strong class="mr-auto">抽检与审计</strong>
        <label><input v-model="sampled" :disabled="busy" type="checkbox" /> 仅看抽检</label>
      </div>
      <p class="text-xs">观察中符合条件 {{ report.would_pass }}（排除模拟） · 自动通过 {{ report.counts.pass ?? 0 }} · 抽检 {{ report.sampled }} · 已复核 {{ report.reviewed }} · 严重商品错配 {{ report.counts.mismatch ?? 0 }} · 人工改选 {{ report.counts.override ?? 0 }}</p>
      <p v-if="!report.items.length" class="text-sm text-neutral-500">暂无记录</p>
      <article v-for="r in report.items" :key="r.id" class="py-2 border-t space-y-1 text-xs break-words">
        <div class="flex items-center flex-wrap gap-2">
          <strong>{{ kinds[r.kind] ?? r.kind }}</strong>
          <span v-if="r.details.mode">{{ modes[r.details.mode] }}</span>
          <span v-if="r.details.simulated">模拟</span>
          <span v-if="r.sampled" class="text-blue-700">抽检</span>
          <span v-if="r.project_id">{{ r.project_id }} · 镜头 {{ (r.index ?? 0)+1 }}</span>
          <span v-if="r.details.chosen">{{ stage === "frame" ? "#" : "v" }}{{ r.details.chosen }}</span>
          <span v-if="r.details.score != null">{{ r.details.score }} 分 · 领先 {{ r.details.margin }}</span>
          <span v-if="r.kind === 'observe' && r.details.would_pass">符合选用条件</span>
          <span>{{ r.details.reason || r.details.note }}</span>
          <button class="ml-auto" v-if="r.kind === 'pass'" @click="open(r)">{{ r.inspection ? kinds[r.inspection.result] : '复核素材' }}</button>
        </div>
        <p class="text-neutral-500 break-all">{{ new Date(r.created_at).toLocaleString() }} · {{ r.actor }} · 策略 v{{ r.revision }} {{ r.details.batch }}</p>
        <details><summary class="cursor-pointer text-neutral-600">查看审计依据</summary><pre class="whitespace-pre-wrap break-all p-2 bg-neutral-50">{{ JSON.stringify(r.details, null, 2) }}</pre></details>
        <div v-if="selected?.id === r.id" class="space-y-2 rounded-xl p-3 bg-neutral-50">
          <div class="flex flex-wrap gap-3">
            <template v-for="(src, i) in media" :key="src">
              <video v-if="!i && stage === 'video'" controls :src="src" class="h-44 max-w-full" />
              <figure v-else><img :src="src" alt="" class="h-40 max-w-full object-contain" /><figcaption>{{ i ? '商品参考图' : '自动选用' }}</figcaption></figure>
            </template>
          </div>
          <p v-if="r.inspection">{{ r.inspection.note }}</p>
          <template v-else>
            <textarea v-model="note" class="w-full p-2 border rounded" placeholder="复核说明，例如商品颜色、型号差异" maxlength="500"></textarea>
            <div class="flex flex-wrap gap-2">
              <button :disabled="busy || media.length !== 1 + (r.details.refs?.length ?? 0)" @click="inspect(r.id,'accepted')">复核通过</button>
              <button :disabled="busy" @click="inspect(r.id,'rejected')">需人工改选</button>
              <button class="text-rose-700" :disabled="busy" @click="inspect(r.id,'mismatch')">严重商品错配并暂停策略</button>
            </div>
          </template>
          <button @click="close">关闭复核</button>
        </div>
      </article>
      <div v-if="report.page > 1 || report.more" class="flex items-center gap-3 justify-end">
        <button :disabled="busy || report.page === 1" @click="load(report.page-1)">上一页</button>
        <span>第 {{ report.page }} 页</span>
        <button :disabled="busy || !report.more" @click="load(report.page+1)">下一页</button>
      </div>
    </template>
  </section>
</template>

<style scoped>
select, button, input[type=number] { border: 1px solid #d4d4d4; border-radius: .55rem; padding: .38rem .65rem; }
input[type=number] { width: 100%; display:block; margin-top:.25rem; }
button:disabled { opacity:.48; cursor:not-allowed; }
button:not(:disabled):hover { border-color:#1d4ed8; }
</style>
