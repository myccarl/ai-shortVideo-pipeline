<script setup lang="ts">
import { tx, txServer } from "@/i18n";
import { computed, reactive, ref, watch } from "vue";
import { selectionEvents, selectionReport, type SelectionReport, type SelectionRow } from "@/api/accountApi";
import type { Workspace } from "@/types/account";

const props = defineProps<{ workspaces: Workspace[] }>();
const workspace = ref(props.workspaces[0]?.id ?? "");
const dimensions = { category: tx("商品类别"), model: tx("生成模型"), rule_version: tx("评分版本") };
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

const percent = (v: number | null) => v == null ? tx("暂无样本") : Number((100 * v).toFixed(2)) + "%";
const duration = (v: number | null) => v == null ? "—" : (v / 1000).toFixed(1) + tx(" 秒");
const reasons: Record<string, string> = {
  simulated: tx("模拟管线"), stale: tx("输入过期"), no_comparison: tx("无同批比较"), preview: tx("仅预览"),
  no_presentation: tx("无展示记录"), cancelled: tx("已取消"), automatic: tx("自动选用"), pending: tx("未实际采用"),
  retry_source: tx("重试改用其他来源"),
};
const actions: Record<string, string> = {
  show: tx("展示"), pick: tx("手选"), switch: tx("改选"), cancel: tx("取消"), restore: tx("切回"), confirm: tx("确认"),
  adopt: tx("实际采用"), fallback: tx("更换来源"), auto: tx("自动选择"), first_review: tx("首次通过"),
};
const label = (r: SelectionRow, n: number | null) => n ? (r.stage === "video" ? "v" : "#") + n : "—";
const metrics = computed(() => {
  const r = report.value;
  if (!r) return [];
  return [
    [tx("可比较样本"), String(r.samples), tx("每轮最多一票")],
    [tx("推荐覆盖率"), percent(r.coverage), r.covered + " / " + r.samples],
    [tx("首选一致率"), percent(r.agreement), r.hits + " / " + r.covered],
    [tx("人工改选率"), percent(r.override), (r.covered - r.hits) + " / " + r.covered],
    [tx("可见推荐采纳率"), percent(r.visible.rate), r.visible.hits + " / " + r.visible.samples],
    [tx("盲选一致率"), percent(r.blind.rate), r.blind.hits + " / " + r.blind.samples],
    [tx("视频首版通过率"), percent(r.first_pass.rate), r.first_pass.hits + " / " + r.first_pass.samples],
    [tx("每次采用费用"), r.cost_per_adoption_cny == null ? tx("暂无样本") : "¥" + r.cost_per_adoption_cny.toFixed(2),
      tx("实测金额占比 ") + percent(r.measured_share)],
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
      error.value = tx("无法读取报表，请检查日期范围和权限。");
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
    if (ticket === historyRequest) error.value = tx("无法读取选择记录");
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
      <h2 class="font-serif ">{{ tx("选择记录与一致率") }}</h2>
      <select v-model="workspace" :aria-label="tx('报表工作区')" class="max-w-full font-medium">
        <option v-for="w in workspaces" :key="w.id" :value="w.id">{{ txServer(w.name) }}</option>
      </select>
      <button class="ml-auto text-blue-700 text-sm" type="button" :disabled="busy" @click="load()">{{ tx("刷新报表") }}</button>
    </div>
    <div class="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs text-neutral-600">
      <label>{{ tx("环节") }}<select v-model="filters.stage"><option value="">{{ tx("全部环节") }}</option><option value="frame">{{ tx("首帧") }}</option><option value="video">{{ tx("视频") }}</option></select></label>
      <label>{{ tx("展示方式") }}<select v-model="filters.mode"><option value="">{{ tx("全部方式") }}</option><option value="visible">{{ tx("常规展示") }}</option><option value="blind">{{ tx("盲选") }}</option></select></label>
      <label v-for="(name, field) in dimensions" :key="field">{{ name }}
        <select v-model="filters[field]">
          <option value="">{{ tx("全部") }}</option>
          <option v-for="item in report?.dimensions[field]" :key="item" :value="item">{{ item === "unscored" ? tx("未评分") : txServer(item) }}</option>
        </select>
      </label>
      <label>{{ tx("开始日期") }}<input v-model="filters.start" type="date" /></label>
      <label>{{ tx("结束日期") }}<input v-model="filters.end" type="date" /></label>
      <button type="button" class="self-end py-2 rounded-lg bg-neutral-100" @click="Object.assign(filters,{stage:'',mode:'',category:'',model:'',rule_version:'',start:'',end:''}); firstOnly=false">{{ tx("清除筛选") }}</button>
    </div>
    <p v-if="error" role="alert" class="text-sm text-rose-700">{{ error }}</p>
    <p v-if="busy" class="text-sm text-neutral-500">{{ tx("正在核对选择记录…") }}</p>
    <template v-else-if="report">
      <div class="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs">
        <div v-for="[name,value,note] in metrics" :key="name" class="bg-neutral-50 rounded-xl p-3">
          <p class="text-neutral-600">{{ name }}</p>
          <p class="text-lg font-semibold my-1 tabular-nums">{{ value }}</p>
          <span class="text-neutral-500">{{ note }}</span>
        </div>
      </div>
      <div class="text-xs flex flex-wrap gap-3 text-neutral-600">
        <span>{{ tx("审核中位数 {0}", [duration(report.median_ms)]) }}</span><span>P90 {{ duration(report.p90_ms) }}</span>
        <span v-if="!report.samples" class="text-amber-800">{{ tx("暂无样本，模拟及未采用记录不计票") }}</span>
        <span v-for="(count, reason) in report.exclusions" :key="reason">{{ reasons[reason] || reason }} {{ count }}</span>
      </div>
      <details class="text-xs text-neutral-600 leading-6">
        <summary class="cursor-pointer">{{ tx("指标口径与样本缺口") }}</summary>
        <p>{{ tx("按北京时间筛选。每个同批、同输入且有实际采用的人工比较计一票。唯一推荐轮次占比为覆盖率。命中和改选分别除以有唯一推荐的有效票数。盲选隐藏顺序提示、分数与标签。") }}</p>
        <p>{{ tx("首帧按实际拍摄输入，视频按最终成片归并。当前多版视频还没有同批推荐。首版通过率单独按首次审核通过的镜头统计，包含单版。历史标记不回填，不依据样本生成工作区偏好。") }}</p>
        <p>{{ tx("审核从展示计至确认。费用含同批候选、重试和评审，未核实部分使用估价。实测占比按金额计算。") }}</p>
      </details>
      <div class="flex flex-wrap gap-3 items-center text-sm">
        <button type="button" :class="!firstOnly && 'font-semibold text-blue-700'" @click="firstOnly=false">{{ tx("比较轮次") }}</button>
        <button type="button" :class="firstOnly && 'font-semibold text-blue-700'" @click="firstOnly=true">{{ tx("首版通过明细") }}</button>
        <span class="ml-auto text-xs">{{ tx("共 {0} 条", [report.total]) }}</span>
      </div>
      <div class="overflow-x-auto">
        <table class="w-full text-xs text-left whitespace-nowrap">
          <thead><tr class="text-neutral-500"><th>{{ tx("日期 / 项目") }}</th><th>{{ tx("环节") }}</th><th>{{ tx("展示") }}</th><th>{{ tx("推荐") }}</th><th>{{ tx("选择") }}</th><th>{{ tx("结果") }}</th><th>{{ tx("审核") }}</th><th>{{ tx("费用") }}</th><th>{{ tx("核对") }}</th></tr></thead>
          <tbody><tr v-for="r in report.details" :key="r.round_id" class="border-t border-neutral-100">
            <td>{{ r.created_at.slice(0,10) }}<br>{{ tx("{0} · 镜头 {1}", [r.project_id, r.index+1]) }}</td>
            <td>{{ r.stage === 'frame' ? tx("首帧") : tx("视频") }}</td>
            <td>{{ r.blind ? tx("盲选") : r.visible ? tx("可见") : tx("无推荐") }}</td>
            <td>{{ firstOnly ? "—" : label(r,r.recommended) }}</td>
            <td>{{ firstOnly ? "—" : label(r,r.chosen) }}</td>
            <td>{{ firstOnly ? (r.chosen ? tx("首版通过") : tx("经过重拍")) : r.exclusion ? reasons[r.exclusion] : !r.recommended ? tx("无唯一推荐") : r.recommended === r.chosen ? tx("命中") : tx("改选") }}</td>
            <td>{{ duration(r.elapsed_ms) }}</td>
            <td>¥{{ r.cost_cny.toFixed(2) }}</td>
            <td><button class="text-blue-700" type="button" @click="inspect(r)">{{ tx("查看记录") }}</button></td>
          </tr></tbody>
        </table>
      </div>
      <div v-if="report.total > report.size" class="flex justify-end items-center gap-4 text-xs">
        <button type="button" :disabled="report.page === 1" @click="load(report.page-1)">{{ tx("上一页") }}</button>
        {{ report.page }} / {{ Math.ceil(report.total/report.size) }}
        <button type="button" :disabled="report.page*report.size >= report.total" @click="load(report.page+1)">{{ tx("下一页") }}</button>
      </div>
      <section v-if="active" class="p-3 space-y-2 rounded-lg bg-blue-50 text-xs break-all" data-testid="selection-history">
        <button class="float-right text-blue-700" type="button" @click="close">{{ tx("关闭记录") }}</button>
        <strong>{{ tx("镜头 {0} · {1} · {2} · {3}", [active.index+1, txServer(active.category), active.model, active.rule_version === "unscored" ? tx("未评分") : active.rule_version]) }}</strong>
        <p>{{ tx("批次 {0} · 输入 {1}", [active.batch_id, active.input_hash || '—']) }}</p>
        <p>{{ tx("展示顺序 {0} · 同批可选 {1} · 合格排序 {2}", [active.order.join(" → ") || '—', active.eligible.join(tx("、")) || '—', active.ranking.join(" → ") || '—']) }}</p>
        <p>{{ tx("偏好对 {0} · 实测 ¥{1} · 估算 ¥{2}", [active.pairs.map(pair => pair.join(" ＞ ")).join(tx("，")) || '—', active.measured_cny.toFixed(4), (active.cost_cny-active.measured_cny).toFixed(4)]) }}</p>
        <p v-for="(e,i) in events" :key="i">{{ e.created_at.slice(0,19).replace("T"," ") }} · {{ actions[e.kind] }} {{ label(e,e.chosen) }} · {{ e.simulated ? tx("模拟 / ") : '' }}{{ e.source === 'manual' ? tx("人工") : e.source === 'refresh' ? tx("批量更新") : e.source === 'canvas' ? tx("画布") : tx("系统默认") }} · {{ e.presentation_id || tx("无展示编号") }}</p>
        <button v-if="more" class="text-blue-700" type="button" @click="inspect(active,true)">{{ tx("更早记录") }}</button>
      </section>
    </template>
  </section>
</template>

<style scoped>
select, input { padding: 7px; border: 1px solid theme("colors.neutral.200"); border-radius: 2px; background: theme("colors.white"); }
label > * { display: block; width: 100%; min-width: 0; margin-top: 4px; }
th, td { padding: 9px 8px 9px 0; }
button:disabled { opacity: .45; }
</style>
