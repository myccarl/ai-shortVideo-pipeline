<script setup lang="ts">
import { tx, txServer } from "@/i18n";
import { engagementSource, platformLabels } from "./experimentLabels";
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
const rate = (v?:number)=>v==null?tx("缺失"):(100*v).toFixed(2)+"%";
const money = (v:number|null)=>v==null?tx("待核实"):"¥"+v.toFixed(2);
const asset = (id:string)=>buildAuthorizedAssetUrl("/api/v1/web/assets/"+encodeURIComponent(id));
const platforms = platformLabels();
const approvals: Record<string, string> = { pending: tx("待审批"), approved: tx("已通过"), revoked: tx("已撤回") };
const traffic: Record<string, string> = { organic: tx("自然"), paid: tx("投流") };
const causes: Record<string, string> = {
  chain_tail_dependency: tx("上游尾帧变化"), whole_scene_full_redo: tx("整场重做"),
  whole_scene_unavailable_fallback_per_shot: tx("整场不可用，改为逐镜重做"),
  missing_per_shot_take: tx("原镜头不可用，需重拍"),
};
const media:Record<string,string> = {subject:tx("商品"), final:tx("成片"), voice_and_captions:tx("原旁白与字幕"), video:tx("镜头视频"), frame:tx("首帧"), dry_voice:tx("干声"), whole_scene_video:tx("整场视频"),
  bgm:tx("背景音乐"), bgm_none:tx("无背景音乐"), tail_source:tx("前镜尾帧"), frame_or_tail:tx("首帧或尾帧")};
function describe(value:unknown) {
  if (!value) return tx("无");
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
  <section :aria-label="tx('实验报告')">
    <div class="tools">
      <button :disabled="busy" @click="run('read')">{{ tx("计算结果报告") }}</button>
      <template v-if="data">
        <select v-model="picked" :disabled="busy" :aria-label="tx('历史报告')">
          <option value="">{{ tx("当前数据") }}</option>
          <option v-for="s in data.history" :key="s.id" :value="s.id">{{ s.frozen_at }} · {{ s.invalidated ? tx("已失效") : s.id }}</option>
        </select>
        <button v-if="!snapshot" :disabled="busy" @click="run('freeze')">{{ tx("冻结本次证据") }}</button>
      </template>
    </div>
    <p v-if="err" role="alert">{{ err }}</p>
    <template v-if="view">
      <div class="lead">
        <small>{{ view.simulated ? tx("模拟实验 · 不计入真实推荐") : tx("人工登记") }} · {{ view.rules.version }}</small>
        <h4>{{ view.decision.winner ? tx("领先版 ")+view.decision.winner : view.decision.group_leader ? tx("仅组内领先 ")+view.decision.group_leader : tx("暂无明确胜者") }}</h4>
        <p v-if="view.decision.gap_pp!==null">{{ tx("前两名完播率相差 {0} 个百分点 · 播放最多 {1}", [view.decision.gap_pp, view.most_views.join(" / ")]) }}</p>
        <p v-for="r in view.decision.reasons" :key="r">{{ txServer(r) }}</p>
        <p>{{ txServer(view.limitation || "") }}</p>
      </div>
      <p v-if="snapshot?.invalidated" role="alert">{{ tx("证据已失效，仅供追溯。请用当前数据重新计算。") }}</p>
      <p>{{ tx("同账号同条件 · 发布时间相差不超过 24 小时 · 72 至 74 小时第一份有效快照 · 每版至少 1,000 播放") }}</p>
      <article v-for="(row,l) in view.rows" :key="l">
        <h4>{{ l }} · {{ txServer(row.explanation) }}</h4>
        <div class="metrics">
          <span>{{ txServer("播放量") }} <b>{{ row.metrics?.views ?? tx("缺失") }}</b></span>
          <span>{{ tx("完播") }} <b>{{ rate(row.metrics?.completion_rate) }}</b></span>
          <span>{{ tx("互动") }} <b>{{ rate(row.metrics?.engagement_rate) }}</b></span>
          <span v-if="view.decision.relative_pp?.[l]!=null">{{ tx("相对 R") }} <b>{{ tx("{0} 个百分点", [view.decision.relative_pp[l]]) }}</b></span>
          <span>{{ tx("新增成本") }} <b>{{ money(row.cost.total_cny) }}</b></span>
        </div>
        <p v-if="row.cost.missing.length">{{ tx("已知小计 {0} · 待核实：{1}", [money(row.cost.known_cny), row.cost.missing.map(txServer).join(tx("、"))]) }}</p>
        <p v-for="reasonText in row.missing" :key="reasonText" class="muted">{{ txServer(reasonText) }}</p>
        <details><summary>{{ tx("看变化 · {0} / r{1}", [row.branch_id, row.revision]) }}</summary>
          <div v-for="shot in row.shots" :key="shot.shot_id">
            {{ tx("镜头 {0} · {1}", [shot.clip_no, shot.visual]) }}
            <a v-if="shot.frame?.asset_id" :href="asset(shot.frame.asset_id)" target="_blank" rel="noreferrer">{{ tx("原始首帧") }}</a>
            <a v-if="shot.asset_id" :href="asset(shot.asset_id)" target="_blank" rel="noreferrer">{{ tx("镜头视频") }}</a>
            <code>{{ shot.sha256 }}</code>
          </div>
          <p v-for="(change,i) in row.changes" :key="'change'+i">
            {{ tx("主动变更：{0} → {1}", [describe(change.before), describe(change.after)]) }}
            <span v-if="change.before_provenance==='legacy_untraced'">{{ tx("（原描述缺少可追溯回执）") }}</span>
          </p>
          <p v-for="(item,i) in row.derived" :key="'derived'+i">
            {{ tx("派生变更：{0} {1}", [item.clip_no ? tx("镜头 ")+item.clip_no : '', item.reason ? causes[item.reason] ?? txServer(item.reason) : media[item.kind] ?? item.kind]) }}
          </p>
          <details v-if="row.reused.length"><summary>{{ tx("复用证据 · {0} 项", [row.reused.length]) }}</summary>
            <p v-for="(item,i) in row.reused" :key="i">
              {{ item.clip_no ? tx("镜头 ")+item.clip_no : '' }} {{ media[item.kind] || item.kind }}
              {{ item.asset_id }}<code>{{ item.sha256 }}</code>
            </p>
          </details>
        </details>
        <details><summary>{{ tx("查看证据") }}</summary>
          <template v-if="row.publication">
            <p>{{ tx("{0} / {1} / {2} · 发布 {3}", [platforms[row.publication.platform] ?? row.publication.platform, row.publication.account, row.publication.item_id, row.publication.published_at]) }}</p>
            <p>{{ row.publication.title }} · {{ row.publication.cover }} · {{ traffic[row.publication.traffic_type] ?? row.publication.traffic_type }} · {{ row.publication.channel }} {{ row.publication.conditions }}</p>
            <p>{{ tx("交付码 {0} · 发布记录 {1}", [row.publication.manifest.code, row.publication.id]) }}</p>
          </template>
          <p v-if="row.snapshot">{{ tx("快照 {0} / r{1} · 截止 {2} · 导入 {3} 第 {4} 行 · 互动来源 {5}", [row.snapshot.id, row.snapshot.revision, row.snapshot.observed_source, row.snapshot.import_id, row.snapshot.line, engagementSource(row.metrics?.engagement_source)]) }}</p>
          <p v-for="e in row.excluded" :key="e.id">{{ e.id }} · {{ txServer(e.reason) }}</p>
        </details>
      </article>
      <p v-if="view.suggestion">{{ txServer(view.suggestion) }}</p>
      <template v-if="snapshot">
        <p>{{ tx("证据 {0} · {1} · {2}", [snapshot.id, snapshot.actor, snapshot.expired ? tx("已过期") : approvals[snapshot.approval] ?? snapshot.approval]) }}</p>
        <div v-if="snapshot.can_manage && !snapshot.invalidated && view.suggestion" class="tools">
          <template v-if="snapshot.approval==='pending' && insights">
            <input v-model.trim="category" :placeholder="tx('适用品类')" />
            <input v-model.trim="style" :placeholder="tx('风格标识（如 product）')" />
            <input v-model.trim="reason" :placeholder="tx('认可原因')" />
            <button :disabled="busy || !category || !style || !reason" @click="run('approve')">{{ tx("批准经验 · 90 天") }}</button>
          </template>
          <template v-if="snapshot.approval==='approved'">
            <input v-model.trim="reason" :placeholder="tx('撤回原因')" />
            <button :disabled="busy || !reason" @click="run('revoke')">{{ tx("撤回经验") }}</button>
          </template>
        </div>
        <p v-for="event in data?.audit.filter(e=>e.result.id===picked)" :key="event.at">{{ event.at }} · {{ event.actor }} · {{ approvals[event.result.approval] ?? event.result.approval }} · {{ event.reason }}</p>
      </template>
    </template>
  </section>
</template>

<style scoped>
.tools,.metrics {display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin:12px 0}
.lead {padding:16px;border-radius: 2px;background:theme("colors.blue.800");color:theme("colors.white")}
.lead h4 {font-size:20px}
h4 {font-weight:650; margin:6px 0}
article {background:theme("colors.white");padding:14px;margin:10px 0;border:1px solid theme("colors.neutral.200");border-radius: 2px;overflow-wrap:anywhere}
input,button,select {max-width:100%;padding:8px;border:1px solid theme("colors.neutral.300");border-radius: 2px;background:theme("colors.white")}
button:enabled:hover {background:theme("colors.neutral.700");color:theme("colors.white")}
button:disabled {opacity:.55}
summary {cursor:pointer; padding:6px 0}
a,summary {color:theme("colors.emerald.700")}
a {text-decoration:underline}
code {display:block; font-size:11px}
.muted,[role=alert] {color:theme("colors.amber.800")}
</style>
