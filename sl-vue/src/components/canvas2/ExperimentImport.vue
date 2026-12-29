<script setup lang="ts">
import FilePicker from "@/components/FilePicker.vue";
import { tx, txServer } from "@/i18n";
import { engagementSource, metricLabel, platformLabels } from "./experimentLabels";
import { computed, ref, watch } from "vue";
import client from "@/api/client";
import { extractApiError } from "@/api/webApi";

type Work = {id:string; account:string; platform:string; item_id:string|null; status:string; manifest:{code:string; label:string}};
type Row = {line:number; state:string; reason?:string; match?:string; label?:string; platform_item_id?:string;
  metrics?:{views:number; completion_rate:number|null; engagement_rate:number|null; engagement_source:string|null}};
type Entry = {result:{import_id:string; inserted?:number}; actor:string; at:string; operation:string};
const props = defineProps<{root:string; publications:Work[]}>();
const emit = defineEmits<{changed:[]}>();
const scopes = computed(() => [...new Set(props.publications.filter(p=>p.status==="bound")
  .map(p=>JSON.stringify([p.platform,p.account])))]);
const platforms = platformLabels();
function scopeLabel(value: string) {
  const [platform, account] = JSON.parse(value);
  return (platforms[platform] ?? platform) + " / " + account;
}
const scope = ref("");
const works = computed(()=>props.publications.filter(p=>p.status==="bound" && JSON.stringify([p.platform,p.account])===scope.value));
const source = ref<File>();
const observed = ref("");
const mappings = ref<Record<number,string>>({});
const corrections = ref<number[]>([]);
const reason = ref("");
const preview = ref<{rows:Row[]; missing:string[]; credential:string}>();
const payload = ref<Record<string,unknown>>();
const history = ref<Entry[]>([]);
const imports = computed(() => history.value.filter(e=>e.operation==="import" && e.result.inserted &&
  !history.value.some(u=>u.operation==="undo" && u.result.import_id===e.result.import_id)));
const msg = ref("");
const busy = ref(false);
const states:Record<string,string> = {new:tx("新增"),invalid:tx("待核对"),conflict:tx("冲突"),duplicate:tx("重复")};
const ready = computed(()=>preview.value?.rows.filter(r=>r.state==="new" || corrections.value.includes(r.line)).length || 0);

function reset() {
  preview.value = undefined;
  payload.value = undefined;
  corrections.value = [];
  reason.value = "";
  msg.value = "";
}
watch(()=>props.publications, () => {scope.value = scopes.value[0] || ""; reset();}, {immediate:true});
watch([source,scope,observed],()=>{reset(); mappings.value={};});
function changeMap() {
  payload.value = undefined;
  msg.value = tx("映射已改变，请重新预览。");
}
async function run(task:()=>Promise<void>) {
  if (busy.value) return;
  busy.value = true;
  msg.value = "";
  try { await task(); } catch (e) { msg.value = extractApiError(e); }
  finally { busy.value = false; }
}
async function refresh() {
  history.value = (await client.get<Entry[]>(props.root+"/imports")).data;
}
async function inspect() {
  const f = source.value;
  if (!f || !scope.value || !observed.value) return;
  if (f.size > 4194304) {msg.value=tx("文件超过 4 MB");return;}
  reset();
  const [platform,account] = JSON.parse(scope.value);
  const content = await new Promise<string>((resolve,reject)=>{
    const reader = new FileReader();
    reader.onload = ()=>resolve(String(reader.result).split(",")[1]);
    reader.onerror = reject;
    reader.readAsDataURL(f);
  });
  const req = {request_id:crypto.randomUUID(), filename:f.name, content, platform, account,
    observed_at:observed.value, mappings:{...mappings.value}};
  const {data} = await client.post(props.root+"/imports/preview",req);
  preview.value = data;
  payload.value = {...req,credential:data.credential};
}
async function commit() {
  if (!payload.value || !ready.value) return;
  const {data} = await client.post(props.root+"/imports/confirm",{...payload.value, corrections:corrections.value, reason:reason.value});
  reset();
  msg.value = tx("已写入 ") + data.inserted + tx(" 条，跳过 ") + data.skipped + tx(" 条。");
  emit("changed");
  await refresh();
}
async function undo(id:string) {
  const explanation = window.prompt(tx("整批撤销将使相关报告和经验失效。请输入原因："))?.trim();
  if (!explanation) return;
  await client.post(props.root+"/imports/undo",{request_id:crypto.randomUUID(),import_id:id,reason:explanation});
  reset();
  msg.value=tx("整批已撤销。");
  emit("changed");
  await refresh();
}
</script>

<template>
  <details @toggle="($event.target as HTMLDetailsElement).open && run(refresh)">
    <summary>{{ tx("作品指标 · 导入与纠错") }}</summary>
    <p v-if="!scopes.length">{{ tx("请先绑定平台作品 ID。") }}</p>
    <fieldset v-else :disabled="busy">
      <label>{{ tx("平台 / 账号") }}<select v-model="scope"><option v-for="s in scopes" :key="s" :value="s">{{ scopeLabel(s) }}</option></select></label>
      <label>{{ tx("统计截止时间") }}<input v-model.trim="observed" placeholder="2026-10-04T10:00:00+08:00" /></label>
      <label>{{ tx("CSV / XLSX · 4 MB 以内") }}<FilePicker accept=".csv,.xlsx" @change="source=($event.target as HTMLInputElement).files?.[0]" /></label>
      <button :disabled="!source || !observed" @click="run(inspect)">{{ tx("预览匹配") }}</button>
      <template v-if="preview">
        <p>{{ tx("未提供列：{0}。仅写入有效行；可按整批撤销。", [preview.missing.map(metricLabel).join(tx("、")) || tx("无")]) }}</p>
        <div class="preview-table">
          <div v-for="r in preview.rows" :key="r.line" class="row">
            <b>{{ tx("第 {0} 行 · {1} · {2}", [r.line, r.label || tx("未绑定"), states[r.state]]) }}</b>
            <span>{{ r.platform_item_id }} {{ r.match==="manual" ? tx("人工映射") : r.match ? tx("作品 ID 命中") : "" }}</span>
            <span v-if="r.metrics">{{ tx("播放 {0} · 完播 {1} · 互动 {2} {3}", [r.metrics.views, r.metrics.completion_rate ?? tx("缺失"), r.metrics.engagement_rate ?? tx("缺失"), engagementSource(r.metrics.engagement_source)]) }}</span>
            <span>{{ txServer(r.reason ?? "") }}</span>
            <select v-if="!r.platform_item_id && r.metrics" v-model="mappings[r.line]" @change="changeMap">
              <option disabled :value="undefined">{{ tx("按交付码选择发布记录") }}</option>
              <option v-for="w in works" :key="w.id" :value="w.id">{{ w.manifest.label }} · {{ w.manifest.code }} / {{ w.item_id }}</option>
            </select>
            <label v-if="r.state==='conflict'"><input v-model="corrections" type="checkbox" :value="r.line" /> {{ tx("确认更正此行") }}</label>
          </div>
        </div>
        <input v-if="corrections.length" v-model.trim="reason" :placeholder="tx('更正原因（必填）')" />
        <button :disabled="!ready || !payload || (!!corrections.length && !reason)" @click="run(commit)">{{ tx("确认写入 {0} 条", [ready]) }}</button>
      </template>
    </fieldset>
    <p role="status">{{ msg }}</p>
    <div v-for="entry in imports" :key="entry.result.import_id" class="row">
      <span>{{ tx("{0} · {1} · {2} 条", [entry.at, entry.actor, entry.result.inserted]) }}</span>
      <button :disabled="busy" @click="run(()=>undo(entry.result.import_id))">{{ tx("整批撤销") }}</button>
    </div>
  </details>
</template>

<style scoped>
details {border-top:1px solid theme("colors.neutral.200");padding:12px 0}
summary {cursor:pointer;font-weight:650}
fieldset,.row {display:flex; flex-wrap:wrap; align-items:center; gap:10px; padding:10px 0;min-width:0}
fieldset>* {max-width:100%}
input,button,select {border:1px solid theme("colors.neutral.300"); padding:7px; border-radius: 2px; max-width:100%;background:theme("colors.white")}
button:disabled {opacity:.55;cursor:not-allowed}
button:enabled:hover {background:theme("colors.neutral.700");color:theme("colors.white")}
.preview-table {width:100%;max-height:320px;overflow:auto;background:theme("colors.white");padding:0 10px}
.row {border-bottom:1px solid theme("colors.neutral.200")}
p {color:theme("colors.neutral.500")}
</style>
