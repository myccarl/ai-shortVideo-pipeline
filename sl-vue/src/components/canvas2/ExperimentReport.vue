<script setup lang="ts">
import { computed, ref } from "vue";
import client from "@/api/client";
import { buildAuthorizedAssetUrl, extractApiError } from "@/api/webApi";

interface Row {
  metrics: {views:number;completion_rate:number;engagement_rate:number;engagement_source:string}|null;
  missing:string[]; excluded:{id:string;reason:string}[];
  cost:{known_cny:number|null;total_cny:number|null;missing:string[]};
  publication:{manifest:{code:string};id:string;item_id:string;published_at:string;traffic_type:string;channel:string;
    account:string;platform:string;title:string;cover:string;conditions:string}|null;
  snapshot:{id:string;import_id:string;line:number;observed_source:string;revision:number}|null;
  branch_id:string;revision:number;explanation:string;
  shots:{shot_id:string;clip_no:number;visual:string;frame?:{asset_id:string};asset_id:string;sha256:string}[];
  changes:{before:unknown;after:unknown;before_provenance?:string}[];
  derived:{clip_no?:number;reason?:string;kind:string}[];
  reused:{clip_no?:number;kind:string;asset_id?:string;sha256?:string}[];
}
interface Report {
  evidence_hash:string;simulated:boolean;name:string;suggestion:string|null;limitation:string;
  decision:{winner:string|null;group_leader?:string;gap_pp:number|null;relative_pp:Record<string,number>|null;
    reasons:string[];ranking:string[]};
  rows:Record<string,Row>;most_views:string[];rules:{version:string};
}
interface Snapshot {id:string; frozen_at:string;actor:string; invalidated:boolean; expired:boolean;
  approval:string;report:Report;can_manage:boolean}
const props = defineProps<{root:string;insights:boolean}>();
const data = ref<{current:Report;history:Snapshot[];audit:{at:string;actor:string;reason:string;result:{id:string;approval:string}}[]}>();
const busy = ref(false);
const err = ref("");
const picked = ref("");
const category = ref("");
const style = ref("");
const reason = ref("");
const snapshot = computed(()=>data.value?.history.find(f=>f.id===picked.value));
const view = computed(()=>snapshot.value?.report || data.value?.current);
const rate = (v?:number)=>v==null?"缺失":(100*v).toFixed(2)+"%";
const money = (v:number|null)=>v==null?"待核实":"¥"+v.toFixed(2);
const asset = (id:string)=>buildAuthorizedAssetUrl("/api/v1/web/assets/"+encodeURIComponent(id));
const media:Record<string,string> = {video:"镜头视频", frame:"首帧", dry_voice:"干声", whole_scene_video:"整场视频",
  bgm:"背景音乐", bgm_none:"无背景音乐", tail_source:"前镜尾帧", frame_or_tail:"首帧或尾帧"};
function describe(value:unknown) {
  if (!value) return "无";
  if (typeof value !== "object") return String(value);
  return "track_id" in value ? String(value.track_id) : JSON.stringify(value);
}

async function run(action:"read"|"freeze"|"approve"|"revoke") {
  busy.value = true;
  err.value = "";
  try {
    if (action==="freeze") {
      const response = await client.post(props.root+"/reports/freeze",{
        request_id:crypto.randomUUID(),evidence_hash:view.value?.evidence_hash,
      });
      picked.value = response.data.id;
    } else if (action!=="read") {
      await client.post(props.root+"/insights/"+picked.value+"/"+action,{
        request_id:crypto.randomUUID(),category:category.value,style:style.value,reason:reason.value,
      });
      reason.value="";
    } else { picked.value = ""; }
    data.value = (await client.get(props.root+"/report")).data;
  } catch(e) { err.value = extractApiError(e); }
  finally { busy.value = false; }
}
</script>

<template>
  <section aria-label="实验报告">
    <div class="tools">
      <button :disabled="busy" @click="run('read')">计算结果报告</button>
      <template v-if="data">
        <select v-model="picked" :disabled="busy" aria-label="历史报告">
          <option value="">当前数据</option>
          <option v-for="s in data.history" :key="s.id" :value="s.id">{{ s.frozen_at }} · {{ s.invalidated ? '已失效' : s.id }}</option>
        </select>
        <button v-if="!snapshot" :disabled="busy" @click="run('freeze')">冻结本次证据</button>
      </template>
    </div>
    <p v-if="err" role="alert">{{ err }}</p>
    <template v-if="view">
      <div class="lead">
        <small>{{ view.simulated ? '模拟实验 · 不计入真实推荐' : '人工登记' }} · {{ view.rules.version }}</small>
        <h4>{{ view.decision.winner ? '领先版 '+view.decision.winner : view.decision.group_leader ? '仅组内领先 '+view.decision.group_leader : '暂无明确胜者' }}</h4>
        <p v-if="view.decision.gap_pp!==null">前两名完播率相差 {{ view.decision.gap_pp }} 个百分点 · 播放最多 {{ view.most_views.join(" / ") }}</p>
        <p v-for="r in view.decision.reasons" :key="r">{{ r }}</p>
        <p>{{ view.limitation }}</p>
      </div>
      <p v-if="snapshot?.invalidated" role="alert">证据已失效，仅供追溯。请用当前数据重新计算。</p>
      <p>同账号同条件 · 发布时间相差不超过 24 小时 · 72 至 74 小时第一份有效快照 · 每版至少 1,000 播放</p>
      <article v-for="(row,l) in view.rows" :key="l">
        <h4>{{ l }} · {{ row.explanation }}</h4>
        <div class="metrics">
          <span>播放 <b>{{ row.metrics?.views ?? '缺失' }}</b></span>
          <span>完播 <b>{{ rate(row.metrics?.completion_rate) }}</b></span>
          <span>互动 <b>{{ rate(row.metrics?.engagement_rate) }}</b></span>
          <span v-if="view.decision.relative_pp?.[l]!=null">相对 R <b>{{ view.decision.relative_pp[l] }} 个百分点</b></span>
          <span>新增成本 <b>{{ money(row.cost.total_cny) }}</b></span>
        </div>
        <p v-if="row.cost.missing.length">已知小计 {{ money(row.cost.known_cny) }} · 待核实：{{ row.cost.missing.join("、") }}</p>
        <p v-for="reasonText in row.missing" :key="reasonText" class="muted">{{ reasonText }}</p>
        <details><summary>看变化 · {{ row.branch_id }} / r{{ row.revision }}</summary>
          <div v-for="shot in row.shots" :key="shot.shot_id">
            镜头 {{ shot.clip_no }} · {{ shot.visual }}
            <a v-if="shot.frame?.asset_id" :href="asset(shot.frame.asset_id)" target="_blank" rel="noreferrer">原始首帧</a>
            <a v-if="shot.asset_id" :href="asset(shot.asset_id)" target="_blank" rel="noreferrer">镜头视频</a>
            <code>{{ shot.sha256 }}</code>
          </div>
          <p v-for="(change,i) in row.changes" :key="'change'+i">
            主动变更：{{ describe(change.before) }} → {{ describe(change.after) }}
            <span v-if="change.before_provenance==='legacy_untraced'">（原描述缺少可追溯回执）</span>
          </p>
          <p v-for="(item,i) in row.derived" :key="'derived'+i">
            派生变更：{{ item.clip_no ? '镜头 '+item.clip_no : '' }} {{ item.reason || item.kind }}
          </p>
          <details v-if="row.reused.length"><summary>复用证据 · {{ row.reused.length }} 项</summary>
            <p v-for="(item,i) in row.reused" :key="i">
              {{ item.clip_no ? '镜头 '+item.clip_no : '' }} {{ media[item.kind] || item.kind }}
              {{ item.asset_id }}<code>{{ item.sha256 }}</code>
            </p>
          </details>
        </details>
        <details><summary>查看证据</summary>
          <template v-if="row.publication">
            <p>{{ row.publication.platform }} / {{ row.publication.account }} / {{ row.publication.item_id }} · 发布 {{ row.publication.published_at }}</p>
            <p>{{ row.publication.title }} · {{ row.publication.cover }} · {{ row.publication.traffic_type }} · {{ row.publication.channel }} {{ row.publication.conditions }}</p>
            <p>交付码 {{ row.publication.manifest.code }} · 发布记录 {{ row.publication.id }}</p>
          </template>
          <p v-if="row.snapshot">快照 {{ row.snapshot.id }} / r{{ row.snapshot.revision }} · 截止 {{ row.snapshot.observed_source }} · 导入 {{ row.snapshot.import_id }} 第 {{ row.snapshot.line }} 行 · 互动来源 {{ row.metrics?.engagement_source }}</p>
          <p v-for="e in row.excluded" :key="e.id">{{ e.id }} · {{ e.reason }}</p>
        </details>
      </article>
      <p v-if="view.suggestion">{{ view.suggestion }}</p>
      <template v-if="snapshot">
        <p>证据 {{ snapshot.id }} · {{ snapshot.actor }} · {{ snapshot.expired?'已过期':snapshot.approval }}</p>
        <div v-if="snapshot.can_manage && !snapshot.invalidated && view.suggestion" class="tools">
          <template v-if="snapshot.approval==='pending' && insights">
            <input v-model.trim="category" placeholder="适用品类" />
            <input v-model.trim="style" placeholder="风格标识（如 product）" />
            <input v-model.trim="reason" placeholder="认可原因" />
            <button :disabled="busy || !category || !style || !reason" @click="run('approve')">批准经验 · 90 天</button>
          </template>
          <template v-if="snapshot.approval==='approved'">
            <input v-model.trim="reason" placeholder="撤回原因" />
            <button :disabled="busy || !reason" @click="run('revoke')">撤回经验</button>
          </template>
        </div>
        <p v-for="event in data?.audit.filter(e=>e.result.id===picked)" :key="event.at">{{ event.at }} · {{ event.actor }} · {{ event.result.approval }} · {{ event.reason }}</p>
      </template>
    </template>
  </section>
</template>

<style scoped>
.tools,.metrics {display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin:12px 0}
.lead {padding:16px;border-radius: 2px;background:#102449;color:white}
.lead h4 {font-size:20px}
h4 {font-weight:650; margin:6px 0}
article {background:white;padding:14px;margin:10px 0;border:1px solid #e2e1e5;border-radius: 2px;overflow-wrap:anywhere}
input,button,select {max-width:100%;padding:8px;border:1px solid #c8c9d1;border-radius: 2px;background:white}
button:enabled:hover {background:#2f394e;color:white}
button:disabled {opacity:.55}
summary {cursor:pointer; padding:6px 0}
a,summary {color:#1e4b3e}
a {text-decoration:underline}
code {display:block; font-size:11px}
.muted,[role=alert] {color:#633814}
</style>
