<script setup lang="ts">
import { tx, txServer } from "@/i18n";
import { platformLabels } from "./experimentLabels";
import { computed, ref } from "vue";
import client from "@/api/client";
import { extractApiError } from "@/api/webApi";
import SceneCompare from "./SceneCompare.vue";
import ExperimentImport from "./ExperimentImport.vue";
import ExperimentReport from "./ExperimentReport.vue";

interface Manifest {
  label: string; code: string; variant_id: string; branch_id: string; revision: number;
  suggested_title: string; suggested_cover: string; simulated: boolean;
  duration_sec: number; sha256: string; authorization: string;
}
interface Publication {
  id: string; manifest: Manifest; account: string; item_id: string | null; published_at: string;
  status: string; version: number; platform: string; primary: boolean; title: string;
  cover: string; channel: string; link: string; traffic_type: string; conditions: string; repost_of: string | null;
}
interface Book {
  publications: Publication[]; import_enabled: boolean; insight_enabled: boolean;
  history: {actor: string; at: string; result: Publication; reason: string}[];
}
const props = defineProps<{projectId: string; experimentId: string}>();
const root = `/api/v1/web/projects/${encodeURIComponent(props.projectId)}/experiments/${encodeURIComponent(props.experimentId)}`;
const labels = ["R", "A", "B", "C"];
const platforms = platformLabels();
const statuses: Record<string, string> = {
  bound: tx("已绑定"), pending: tx("待绑定"), deleted: tx("已删帖"), withdrawn: tx("已撤回"),
};
const error = ref("");
const busy = ref(false);
const book = ref<Book>();
const slots = ref<Record<string, {manifest?: Manifest; error?: string}>>({});
const selected = ref<Manifest>();
const pair = ref(["R","B"]);
const comparing = ref(false);
const reportVersion = ref(0);
const branches = computed(() => pair.value.flatMap(l => {
  const m = slots.value[l]?.manifest;
  return m ? [{id:m.branch_id, name:l, head:m.revision, baseline:l==="R", chosen:false, archived:false, meta_version:0}] : [];
}));
const base = ref({account:"", platform:"douyin", traffic_type:"organic"});
const defaults = () => ({...base.value, item_id:"", published_at:"", channel:"", conditions:"", link:"", title:"", cover:"",
  rights_confirmed:false, platform_declared:false, primary:true, reason:"", repost_of:null as string | null});
const form = ref(defaults());
const editing = ref<Publication>();
const requestId = ref("");
const url = (id:string) => root + "/variants/" + encodeURIComponent(id) + "/delivery";

async function load() {
  busy.value = true;
  error.value = "";
  try {
    const {data: exp} = await client.get(root);
    base.value = {account:exp.account, platform:exp.platform, traffic_type:exp.traffic_type};
    const nextBook = (await client.get<Book>(root + "/publications")).data;
    const nextSlots: typeof slots.value = {};
    await Promise.all(exp.variants.map(async (v:{label:string;id:string}) => {
      try {
        nextSlots[v.label] = {manifest:(await client.get<Manifest>(url(v.id))).data};
      } catch (e) { nextSlots[v.label] = {error:extractApiError(e)}; }
    }));
    selected.value = undefined;
    slots.value = nextSlots;
    book.value = nextBook;
    reportVersion.value++;
  } catch (e) { error.value = extractApiError(e); }
  finally { busy.value = false; }
}

function start(m:Manifest, p?:Publication, repost=false) {
  selected.value = m;
  editing.value = repost ? undefined : p;
  form.value = {...defaults(), title:m.suggested_title, cover:txServer(m.suggested_cover)};
  if (p) {
    const {platform, account, item_id, published_at, channel, conditions, link, traffic_type, title, cover, primary, repost_of} = p;
    Object.assign(form.value, {platform, account, channel, conditions, traffic_type, title, cover, primary:!repost && primary,
      item_id:repost ? "" : item_id || "", published_at:repost ? "" : published_at, link:repost ? "" : link,
      repost_of:repost ? p.id : repost_of});
  }
  requestId.value = crypto.randomUUID();
  error.value = "";
}

async function save(status?:string) {
  const m = selected.value;
  if (!m || busy.value) return;
  const command = {request_id:requestId.value, publication_id:editing.value?.id, version:editing.value?.version};
  const payload = status ? {...command, status, reason:form.value.reason} :
    {...command, ...form.value, item_id:form.value.item_id.trim() || null, label:m.label, delivery_code:m.code};
  busy.value = true;
  try {
    await client.post(root + "/publications" + (status ? "/withdraw" : ""), payload);
    await load();
  } catch (e) { error.value = extractApiError(e); }
  finally { busy.value = false; }
}

async function download(m: Manifest, video: boolean) {
  busy.value = true;
  error.value = "";
  try {
    const blob = video ? (await client.get<Blob>(url(m.variant_id), {params:{download:true}, responseType:"blob"})).data
      : new Blob([JSON.stringify(m, null, 2)], {type:"application/json"});
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = m.label + "-" + m.code + (video ? ".mp4" : ".json");
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 30000);
  } catch { error.value = tx("下载未完成，请刷新核对成片版本和授权。"); }
  finally { busy.value = false; }
}
</script>

<template>
  <section class="publish" :aria-label="tx('发布与复盘')">
    <header>
      <h3 class="font-serif">{{ tx("交付与复盘") }}</h3>
      <button :disabled="busy" data-testid="delivery-open" @click="load">{{ busy ? tx("正在核对") : book ? tx("刷新交付") : tx("核对四版成片") }}</button>
    </header>
    <p>{{ tx("下载和并排对比都不会发布。请在平台手动发布后，再登记作品。") }}</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <div v-if="book">
      <div class="pair">
        <select v-for="i in [0,1]" :key="i" v-model="pair[i]" :aria-label="i ? tx('右侧版本') : tx('左侧版本')">
          <option v-for="l in labels" :key="l" :disabled="!slots[l]?.manifest">{{ l }}</option>
        </select>
        <button :disabled="branches.length!==2 || pair[0]===pair[1]" @click="comparing=true">{{ tx("并排对比") }}</button>
      </div>
      <SceneCompare v-if="comparing" :project-id="projectId" :branches="branches" :scenes="[]" @close="comparing=false" />
      <div class="versions">
        <article v-for="{manifest:m, label} in labels.map(label=>({label, manifest:slots[label]?.manifest}))" :key="label">
          <strong>{{ label }} · {{ label==='R' ? tx("原片对照") : tx("实验版") }}</strong>
          <template v-if="m">
            <p>{{ tx("r{0} · {1} 秒 · {2}", [m.revision, m.duration_sec, m.simulated ? tx("模拟") : tx("需人工声明")]) }}</p>
            <code :title="m.sha256">{{ m.code }}</code>
            <div class="pair">
              <button :disabled="busy" @click="download(m,true)">{{ tx("下载成片") }}</button>
              <button :disabled="busy" @click="download(m,false)">{{ tx("清单") }}</button>
              <button :disabled="busy" :data-testid="'register-'+label" @click="start(m)">{{ m.simulated ? tx("模拟登记") : tx("登记作品") }}</button>
            </div>
          </template>
          <p v-else>{{ slots[label]?.error || tx("核对中") }}</p>
        </article>
      </div>
      <h4>{{ tx("已登记作品 · {0}", [book.publications.length]) }}</h4>
      <article v-for="p in book.publications" :key="p.id" class="pair">
        <strong>{{ p.manifest.label }} {{ p.manifest.simulated ? tx("模拟") : "" }} · {{ p.primary ? tx("主发布") : tx("补充") }}</strong>
        <span>{{ platforms[p.platform] ?? p.platform }} / {{ p.account }} / {{ p.item_id || tx("待绑定") }} · {{ p.published_at }}</span>
        <button v-if="['pending','bound'].includes(p.status)" :disabled="busy" @click="start(p.manifest,p)">{{ tx("更正或撤回") }}</button>
        <span v-else>{{ p.status==="deleted" ? tx("已删帖") : tx("已撤回") }}</span>
        <button :disabled="busy" @click="start(p.manifest,p,true)">{{ tx("另记重发") }}</button>
      </article>
      <form v-if="selected" @submit.prevent="save()">
        <h4>{{ selected.label }} · {{ txServer(selected.authorization) }} · {{ selected.code }}</h4>
        <div class="fields">
          <label>{{ tx("平台") }}<select v-model="form.platform"><option v-for="(name,key) in platforms" :key="key" :value="key">{{ name }}</option></select></label>
          <label>{{ tx("账号") }}<input v-model.trim="form.account" required /></label>
          <label>{{ tx("作品 ID（可后补）") }}<input v-model.trim="form.item_id" /></label>
          <label>{{ tx("发布时间（含时区）") }}<input v-model="form.published_at" required placeholder="2026-10-01T10:00:00+08:00" /></label>
          <label>{{ tx("标题") }}<input v-model="form.title" required /></label><label>{{ tx("封面描述") }}<input v-model="form.cover" required /></label>
          <label>{{ tx("流量") }}<select v-model="form.traffic_type"><option value="organic">{{ tx("自然") }}</option><option value="paid">{{ tx("投流") }}</option></select></label>
          <label>{{ tx("渠道") }}<input v-model="form.channel" required /></label>
          <label v-if="form.traffic_type==='paid'">{{ tx("投放条件") }}<input v-model="form.conditions" required /></label>
          <label>{{ tx("公开链接（可选）") }}<input v-model.trim="form.link" type="url" /></label>
          <label v-if="editing">{{ tx("更正或撤回原因") }}<input v-model="form.reason" required /></label>
        </div>
        <div class="pair">
          <label><input v-model="form.primary" type="checkbox" /> {{ tx("主发布") }}</label>
          <label><input v-model="form.rights_confirmed" type="checkbox" required /> {{ tx("已核对版权") }}</label>
          <label><input v-model="form.platform_declared" type="checkbox" required /> {{ tx("已核对平台声明") }}</label>
          <button :disabled="busy">{{ editing ? tx("保存更正") : tx("确认登记") }}</button>
          <template v-if="editing">
            <button v-for="status in ['withdrawn','deleted']" :key="status" type="button" :disabled="busy || !form.reason" @click="save(status)">
              {{ status==='withdrawn' ? tx("撤回登记") : tx("标记删帖") }}
            </button>
          </template>
          <button type="button" :disabled="busy" @click="selected=undefined">{{ tx("取消") }}</button>
        </div>
      </form>
      <details><summary>{{ tx("登记历史") }}</summary>
        <p v-for="h in book.history" :key="h.result.id+h.result.version">{{ h.at }} · {{ h.actor }} · {{ h.result.manifest.label }} · {{ h.result.item_id }} · {{ statuses[h.result.status] ?? h.result.status }} · {{ h.reason }}</p>
      </details>
      <ExperimentImport v-if="book.import_enabled" :root="root" :publications="book.publications" @changed="reportVersion++" />
      <ExperimentReport :key="reportVersion" :root="root" :insights="book.insight_enabled === true" />
    </div>
  </section>
</template>

<style scoped>
.publish { margin:20px 0; padding:16px; background:theme("colors.neutral.50"); border:1px solid theme("colors.neutral.200"); border-radius: 2px; color:theme("colors.neutral.800"); font-size:13px; overflow-wrap:anywhere; }
header,.pair { display:flex; flex-wrap:wrap; gap:8px; align-items:center; margin:8px 0; }
header {justify-content:space-between}
h3,h4 {font-weight:650; margin:12px 0}
h3 {font-size:17px}
.versions,.fields {display:grid; grid-template-columns:repeat(auto-fit,minmax(min(215px,100%),1fr)); gap:10px; margin:12px 0}
article,form {padding:12px; background:theme("colors.white"); border:1px solid theme("colors.neutral.200"); border-radius: 2px}
input,button,select {background:theme("colors.white"); padding:7px; border:1px solid theme("colors.neutral.300"); border-radius: 2px; max-width:100%}
.fields label {display:grid; gap:4px; min-width:0}
button:not(:disabled):hover,header button,button:not([type]):last-child {color:theme("colors.white"); background:theme("colors.neutral.700")}
button:disabled {opacity:.55; cursor:not-allowed}
summary {cursor:pointer; margin:12px 0}
p {color:theme("colors.neutral.500"); margin:6px 0}
[role=alert] {color:theme("colors.rose.700")}
</style>
