<script setup lang="ts">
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
const states:Record<string,string> = {new:"新增",invalid:"待核对",conflict:"冲突",duplicate:"重复"};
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
  msg.value = "映射已改变，请重新预览。";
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
  if (f.size > 4194304) {msg.value="文件超过 4 MB";return;}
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
  msg.value = "已写入 " + data.inserted + " 条，跳过 " + data.skipped + " 条。";
  emit("changed");
  await refresh();
}
async function undo(id:string) {
  const explanation = window.prompt("整批撤销将使相关报告和经验失效。请输入原因：")?.trim();
  if (!explanation) return;
  await client.post(props.root+"/imports/undo",{request_id:crypto.randomUUID(),import_id:id,reason:explanation});
  reset();
  msg.value="整批已撤销。";
  emit("changed");
  await refresh();
}
</script>

<template>
  <details @toggle="($event.target as HTMLDetailsElement).open && run(refresh)">
    <summary>作品指标 · 导入与纠错</summary>
    <p v-if="!scopes.length">请先绑定平台作品 ID。</p>
    <fieldset v-else :disabled="busy">
      <label>平台 / 账号<select v-model="scope"><option v-for="s in scopes" :key="s" :value="s">{{ JSON.parse(s).join(' / ') }}</option></select></label>
      <label>统计截止时间<input v-model.trim="observed" placeholder="2026-10-04T10:00:00+08:00" /></label>
      <label>CSV / XLSX · 4 MB 以内<input type="file" accept=".csv,.xlsx" @change="source=($event.target as HTMLInputElement).files?.[0]" /></label>
      <button :disabled="!source || !observed" @click="run(inspect)">预览匹配</button>
      <template v-if="preview">
        <p>未提供列：{{ preview.missing.join("、") || "无" }}。仅写入有效行；可按整批撤销。</p>
        <div class="preview-table">
          <div v-for="r in preview.rows" :key="r.line" class="row">
            <b>第 {{ r.line }} 行 · {{ r.label || "未绑定" }} · {{ states[r.state] }}</b>
            <span>{{ r.platform_item_id }} {{ r.match==="manual" ? "人工映射" : r.match ? "作品 ID 命中" : "" }}</span>
            <span v-if="r.metrics">播放 {{ r.metrics.views }} · 完播 {{ r.metrics.completion_rate ?? "缺失" }} · 互动 {{ r.metrics.engagement_rate ?? "缺失" }} {{ r.metrics.engagement_source }}</span>
            <span>{{ r.reason }}</span>
            <select v-if="!r.platform_item_id && r.metrics" v-model="mappings[r.line]" @change="changeMap">
              <option disabled :value="undefined">按交付码选择发布记录</option>
              <option v-for="w in works" :key="w.id" :value="w.id">{{ w.manifest.label }} · {{ w.manifest.code }} / {{ w.item_id }}</option>
            </select>
            <label v-if="r.state==='conflict'"><input v-model="corrections" type="checkbox" :value="r.line" /> 确认更正此行</label>
          </div>
        </div>
        <input v-if="corrections.length" v-model.trim="reason" placeholder="更正原因（必填）" />
        <button :disabled="!ready || !payload || (!!corrections.length && !reason)" @click="run(commit)">确认写入 {{ ready }} 条</button>
      </template>
    </fieldset>
    <p role="status">{{ msg }}</p>
    <div v-for="entry in imports" :key="entry.result.import_id" class="row">
      <span>{{ entry.at }} · {{ entry.actor }} · {{ entry.result.inserted }} 条</span>
      <button :disabled="busy" @click="run(()=>undo(entry.result.import_id))">整批撤销</button>
    </div>
  </details>
</template>

<style scoped>
details {border-top:1px solid #e2e1e5;padding:12px 0}
summary {cursor:pointer;font-weight:650}
fieldset,.row {display:flex; flex-wrap:wrap; align-items:center; gap:10px; padding:10px 0;min-width:0}
fieldset>* {max-width:100%}
input,button,select {border:1px solid #c8c9d1; padding:7px; border-radius: 2px; max-width:100%;background:white}
button:disabled {opacity:.55;cursor:not-allowed}
button:enabled:hover {background:#2f394e;color:white}
.preview-table {width:100%;max-height:320px;overflow:auto;background:white;padding:0 10px}
.row {border-bottom:1px solid #e2e1e5}
p {color:#596274}
</style>
