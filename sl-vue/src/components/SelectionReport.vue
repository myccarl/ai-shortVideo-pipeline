<script setup lang="ts">
import { computed, reactive, ref, watch } from "vue";
import { selectionEvents, selectionReport, type SelectionReport, type SelectionRow } from "@/api/accountApi";
import type { Workspace } from "@/types/account";

const props = defineProps<{ workspaces: Workspace[] }>();
const workspace = ref(props.workspaces[0]?.id ?? "");
const dimensions = { category: "商品类别", model: "生成模型", rule_version: "评分版本" };
const filters = reactive({ stage: "", mode: "", category: "", model: "", rule_version: "", start: "", end: "" });
const report = ref<SelectionReport>();
const error = ref("");
const busy = ref(false);
const firstOnly = ref(false);
const active = ref<SelectionRow>();
const events = ref<SelectionRow[]>([]);
const more = ref(false);
const historyPage = ref(0);
let sequence = 0;
let historyRequest = 0;

const percent = (v: number | null) => v == null ? "暂无样本" : Number((100 * v).toFixed(2)) + "%";
const duration = (v: number | null) => v == null ? "—" : (v / 1000).toFixed(1) + " 秒";
const reasons: Record<string, string> = {
  simulated: "模拟管线", stale: "输入过期", no_comparison: "无同批比较", preview: "仅预览",
  no_presentation: "无展示记录", cancelled: "已取消", automatic: "自动选用", pending: "未实际采用",
  retry_source: "重试改用其他来源",
};
const actions: Record<string, string> = {
  show: "展示", pick: "手选", switch: "改选", cancel: "取消", restore: "切回", confirm: "确认",
  adopt: "实际采用", fallback: "更换来源", auto: "自动选择", first_review: "首次通过",
};
const label = (r: SelectionRow, n: number | null) => n ? (r.stage === "video" ? "v" : "#") + n : "—";
const metrics = computed(() => {
  const r = report.value;
  if (!r) return [];
  return [
    ["可比较样本", String(r.samples), "每轮最多一票"],
    ["推荐覆盖率", percent(r.coverage), r.covered + " / " + r.samples],
    ["首选一致率", percent(r.agreement), r.hits + " / " + r.covered],
    ["人工改选率", percent(r.override), (r.covered - r.hits) + " / " + r.covered],
    ["可见推荐采纳率", percent(r.visible.rate), r.visible.hits + " / " + r.visible.samples],
    ["盲选一致率", percent(r.blind.rate), r.blind.hits + " / " + r.blind.samples],
    ["视频首版通过率", percent(r.first_pass.rate), r.first_pass.hits + " / " + r.first_pass.samples],
    ["每次采用费用", r.cost_per_adoption_cny == null ? "暂无样本" : "¥" + r.cost_per_adoption_cny.toFixed(2),
      "实测金额占比 " + percent(r.measured_share)],
  ];
});

function close() {
  ++historyRequest;
  active.value = undefined;
  events.value = [];
  more.value = false;
  historyPage.value = 0;
}
async function load(page = 1) {
  const ticket = ++sequence;
  close();
  error.value = "";
  busy.value = true;
  const params = Object.fromEntries(Object.entries(filters).filter(([, value]) => value));
  try {
    const result = await selectionReport(workspace.value, { ...params, page, size: 10, first_only: firstOnly.value });
    if (ticket === sequence) report.value = result;
  } catch {
    if (ticket === sequence) {
      report.value = undefined;
      error.value = "无法读取报表，请检查日期范围和权限。";
    }
  } finally {
    if (ticket === sequence) busy.value = false;
  }
}
async function inspect(row: SelectionRow, append = false) {
  if (!append) close();
  const ticket = ++historyRequest;
  active.value = row;
  try {
    const result = await selectionEvents(workspace.value, row, historyPage.value + 1);
    if (ticket !== historyRequest) return;
    events.value.push(...result.events);
    more.value = result.more;
    historyPage.value++;
  } catch {
    if (ticket === historyRequest) error.value = "无法读取选择记录";
  }
}
watch(workspace, () => {
  report.value = undefined;
  Object.assign(filters, { category: "", model: "", rule_version: "" });
});
watch([workspace, filters, firstOnly], () => void load(), { immediate: true, deep: true });
</script>

<template>
  <section class="min-w-0 rounded-2xl border border-neutral-200 bg-white p-4 sm:p-5 space-y-4" data-testid="selection-report">
    <div class="flex flex-wrap items-center gap-3">
      <h2 class="font-serif ">选择记录与一致率</h2>
      <select v-model="workspace" aria-label="报表工作区" class="max-w-full font-medium">
        <option v-for="w in workspaces" :key="w.id" :value="w.id">{{ w.name }}</option>
      </select>
      <button class="ml-auto text-blue-700 text-sm" type="button" :disabled="busy" @click="load()">刷新报表</button>
    </div>
    <div class="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs text-neutral-600">
      <label>环节<select v-model="filters.stage"><option value="">全部环节</option><option value="frame">首帧</option><option value="video">视频</option></select></label>
      <label>展示方式<select v-model="filters.mode"><option value="">全部方式</option><option value="visible">常规展示</option><option value="blind">盲选</option></select></label>
      <label v-for="(name, field) in dimensions" :key="field">{{ name }}
        <select v-model="filters[field]">
          <option value="">全部</option>
          <option v-for="item in report?.dimensions[field]" :key="item" :value="item">{{ item === "unscored" ? "未评分" : item }}</option>
        </select>
      </label>
      <label>开始日期<input v-model="filters.start" type="date" /></label>
      <label>结束日期<input v-model="filters.end" type="date" /></label>
      <button type="button" class="self-end py-2 rounded-lg bg-neutral-100" @click="Object.assign(filters,{stage:'',mode:'',category:'',model:'',rule_version:'',start:'',end:''}); firstOnly=false">清除筛选</button>
    </div>
    <p v-if="error" role="alert" class="text-sm text-rose-700">{{ error }}</p>
    <p v-if="busy" class="text-sm text-neutral-500">正在核对选择记录…</p>
    <template v-else-if="report">
      <div class="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs">
        <div v-for="[name,value,note] in metrics" :key="name" class="bg-neutral-50 rounded-xl p-3">
          <p class="text-neutral-600">{{ name }}</p>
          <p class="text-lg font-semibold my-1 tabular-nums">{{ value }}</p>
          <span class="text-neutral-500">{{ note }}</span>
        </div>
      </div>
      <div class="text-xs flex flex-wrap gap-3 text-neutral-600">
        <span>审核中位数 {{ duration(report.median_ms) }}</span><span>P90 {{ duration(report.p90_ms) }}</span>
        <span v-if="!report.samples" class="text-amber-800">暂无样本，模拟及未采用记录不计票</span>
        <span v-for="(count, reason) in report.exclusions" :key="reason">{{ reasons[reason] || reason }} {{ count }}</span>
      </div>
      <details class="text-xs text-neutral-600 leading-6">
        <summary class="cursor-pointer">指标口径与样本缺口</summary>
        <p>按北京时间筛选。每个同批、同输入且有实际采用的人工比较计一票。唯一推荐轮次占比为覆盖率。命中和改选分别除以有唯一推荐的有效票数。盲选隐藏顺序提示、分数与标签。</p>
        <p>首帧按实际拍摄输入，视频按最终成片归并。当前多版视频还没有同批推荐。首版通过率单独按首次审核通过的镜头统计，包含单版。历史标记不回填，不依据样本生成工作区偏好。</p>
        <p>审核从展示计至确认。费用含同批候选、重试和评审，未核实部分使用估价。实测占比按金额计算。</p>
      </details>
      <div class="flex flex-wrap gap-3 items-center text-sm">
        <button type="button" :class="!firstOnly && 'font-semibold text-blue-700'" @click="firstOnly=false">比较轮次</button>
        <button type="button" :class="firstOnly && 'font-semibold text-blue-700'" @click="firstOnly=true">首版通过明细</button>
        <span class="ml-auto text-xs">共 {{ report.total }} 条</span>
      </div>
      <div class="overflow-x-auto">
        <table class="w-full text-xs text-left whitespace-nowrap">
          <thead><tr class="text-neutral-500"><th>日期 / 项目</th><th>环节</th><th>展示</th><th>推荐</th><th>选择</th><th>结果</th><th>审核</th><th>费用</th><th>核对</th></tr></thead>
          <tbody><tr v-for="r in report.details" :key="r.round_id" class="border-t border-neutral-100">
            <td>{{ r.created_at.slice(0,10) }}<br>{{ r.project_id }} · 镜头 {{ r.index+1 }}</td>
            <td>{{ r.stage === 'frame' ? '首帧' : '视频' }}</td>
            <td>{{ r.blind ? "盲选" : r.visible ? "可见" : "无推荐" }}</td>
            <td>{{ firstOnly ? "—" : label(r,r.recommended) }}</td>
            <td>{{ firstOnly ? "—" : label(r,r.chosen) }}</td>
            <td>{{ firstOnly ? (r.chosen ? "首版通过" : "经过重拍") : r.exclusion ? reasons[r.exclusion] : !r.recommended ? "无唯一推荐" : r.recommended === r.chosen ? "命中" : "改选" }}</td>
            <td>{{ duration(r.elapsed_ms) }}</td>
            <td>¥{{ r.cost_cny.toFixed(2) }}</td>
            <td><button class="text-blue-700" type="button" @click="inspect(r)">查看记录</button></td>
          </tr></tbody>
        </table>
      </div>
      <div v-if="report.total > report.size" class="flex justify-end items-center gap-4 text-xs">
        <button type="button" :disabled="report.page === 1" @click="load(report.page-1)">上一页</button>
        {{ report.page }} / {{ Math.ceil(report.total/report.size) }}
        <button type="button" :disabled="report.page*report.size >= report.total" @click="load(report.page+1)">下一页</button>
      </div>
      <section v-if="active" class="p-3 space-y-2 rounded-lg bg-blue-50 text-xs break-all" data-testid="selection-history">
        <button class="float-right text-blue-700" type="button" @click="close">关闭记录</button>
        <strong>镜头 {{ active.index+1 }} · {{ active.category }} · {{ active.model }} · {{ active.rule_version }}</strong>
        <p>批次 {{ active.batch_id }} · 输入 {{ active.input_hash || '—' }}</p>
        <p>展示顺序 {{ active.order.join(" → ") || '—' }} · 同批可选 {{ active.eligible.join("、") || '—' }} · 合格排序 {{ active.ranking.join(" → ") || '—' }}</p>
        <p>偏好对 {{ active.pairs.map(pair => pair.join(" ＞ ")).join("，") || '—' }} · 实测 ¥{{ active.measured_cny.toFixed(4) }} · 估算 ¥{{ (active.cost_cny-active.measured_cny).toFixed(4) }}</p>
        <p v-for="(e,i) in events" :key="i">{{ e.created_at.slice(0,19).replace("T"," ") }} · {{ actions[e.kind] }} {{ label(e,e.chosen) }} · {{ e.simulated ? '模拟 / ' : '' }}{{ e.source === 'manual' ? '人工' : e.source === 'refresh' ? '批量更新' : e.source === 'canvas' ? '画布' : '系统默认' }} · {{ e.presentation_id || '无展示编号' }}</p>
        <button v-if="more" class="text-blue-700" type="button" @click="inspect(active,true)">更早记录</button>
      </section>
    </template>
  </section>
</template>

<style scoped>
select, input { padding: 7px; border: 1px solid #e2e1e5; border-radius: 2px; background: white; }
label > * { display: block; width: 100%; min-width: 0; margin-top: 4px; }
th, td { padding: 9px 8px 9px 0; }
button:disabled { opacity: .45; }
</style>
