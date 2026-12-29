<script setup lang="ts">
import { tx, txServer } from "@/i18n";
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import client from "@/api/client";
import { buildAuthorizedAssetUrl, extractApiError } from "@/api/webApi";

type Mode = "per_shot" | "whole_scene" | "compose";
interface Quote {
  mode: Mode;
  scene_id: string | null;
  quote_id: string;
  input_hash: string;
  revision: number;
  version: string;
  transition: string;
  scope: string;
  total_cny: number;
  history_cny: number;
  reserved_cny: number;
  affordable: boolean;
  parent_hold?: boolean;
  breakdown_cny: Record<string, number>;
  steps: { shots: { clip_no: number; seconds: number }[]; source: string; reuse: boolean; cost_cny: number }[];
}
interface Order {
  order_id: string;
  branch_id: string;
  revision: number;
  sequence?: number;
  status: string;
  quote: Quote;
  error?: string;
  settled_cny?: number;
  released_cny?: number;
  unverified_cny?: number;
  cancel_requested?: boolean;
  actions: { key: string; kind: string; step: number; state: string; amount_cny?: number; media?: { asset_id: string } }[];
}
const props = defineProps<{ projectId: string; branchId: string; initialScene?: string; initialMode?: string; revision: number; scenes: { id: string; name: string }[] }>();
const emit = defineEmits<{ selected: []; busy: [boolean] }>();
const root = `/api/v1/web/projects/${props.projectId}`;
const branch = `${root}/branches/${props.branchId}`;
const modes: Record<Mode, string> = { per_shot: tx("逐镜"), whole_scene: tx("整场"), compose: tx("合成") };
const parts: Record<string, string> = { image: tx("图片"), video: tx("视频"), review: tx("评审"), retry: tx("重试"), voice: tx("配音"), captions: tx("字幕"), post: tx("后期") };
const sources: Record<string, string> = { picked: tx("手选首帧"), tail: tx("接续尾帧"), fresh: tx("生成首帧"), shared: tx("复用首帧") };
const states: Record<string, string> = {
  queued: tx("排队中"), running: tx("执行中"), pending: tx("等待回执"), completed: tx("已完成"), cancelled: tx("已取消"),
  failed: tx("失败"), expired: tx("输入已变化"), unverified: tx("待核实"), interrupted: tx("已中断"), preview_only: tx("仅供预览"),
  returned: tx("已返回"), done: tx("完成"), ready: tx("待执行"), released: tx("已释放"), unknown: tx("待核实"),
  submitting: tx("提交中"), submitted: tx("已提交"), preview: tx("仅供预览"),
};
const sid = ref(props.initialScene || props.scenes[0]?.id);
const scope = ref(props.initialMode ? "new" : "refresh");
const transition = ref("cut");
const items = ref<{ mode: Mode; quote?: Quote; unavailable?: string; request: string }[]>([]);
const combined = ref<{ total_cny: number; shared_cny: number; affordable: boolean }>();
const orders = ref<Order[]>([]);
const active = computed(() => orders.value.some(o => ["queued", "running", "pending"].includes(o.status)));
const busy = ref(false);
const error = ref("");
const money = (value: number) => "¥" + value.toFixed(2);
const mediaUrl = (asset: string) => buildAuthorizedAssetUrl("/api/v1/web/assets/" + asset);
let timer: ReturnType<typeof setTimeout> | undefined;
let closed = false;

function clearQuote() {
  items.value = [];
  combined.value = undefined;
}
watch([sid, scope, transition], clearQuote);
function update(order: Order) {
  if (closed || order.branch_id !== props.branchId) return;
  const i = orders.value.findIndex(o => o.order_id === order.order_id);
  if (i < 0) orders.value.unshift(order);
  else if ((order.sequence ?? 0) >= (orders.value[i].sequence ?? 0)) orders.value[i] = order;
}
async function reload() {
  clearTimeout(timer);
  if (closed) return;
  try {
    const { data } = await client.get(branch + "/renders");
    for (const row of [...data.orders].reverse()) update(row);
  } catch (e) {
    error.value = extractApiError(e);
  } finally {
    clearTimeout(timer);
    if (!closed && orders.value.some(o => ["queued", "running"].includes(o.status))) {
      timer = setTimeout(reload, 1200);
    }
  }
}
watch(active, value => emit("busy", value));
defineExpose({ reload });
onMounted(reload);
onBeforeUnmount(() => { closed = true; clearTimeout(timer); });

async function run(fn: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  try { await fn(); }
  catch (e) { error.value = extractApiError(e); }
  finally { busy.value = false; }
}
function quote(compose: boolean) {
  run(async () => {
    clearQuote();
    const path = compose ? "/compose/quote" : `/scenes/${sid.value}/quote`;
    const { data } = await client.post(branch + path, {
      revision: props.revision, scope: scope.value, transition: transition.value,
    });
    combined.value = data.combined;
    const keys: Mode[] = compose ? ["compose"] : ["per_shot", "whole_scene"];
    items.value = keys.map(mode => ({
      mode, quote: data[mode].quote_id ? data[mode] : undefined,
      unavailable: data[mode].unavailable, request: crypto.randomUUID(),
    }));
  });
}
function confirmOrder(q: Quote, request_id: string) {
  run(async () => {
    const { revision, scene_id, mode, quote_id, input_hash, version, scope, transition } = q;
    const { data } = await client.post(branch + (mode === "compose" ? "/compose" : "/renders"), {
      revision, scene_id, mode, quote_id, input_hash, version, scope, transition, request_id, maximum_cny: q.total_cny,
    });
    update(data);
    clearQuote();
    await reload();
  });
}
function change(o: Order, action: "select" | "resume" | "cancel") {
  run(async () => {
    if (action === "select") {
      await client.post(branch + "/select", { order_id: o.order_id, revision: props.revision, request_id: crypto.randomUUID() });
      emit("selected");
    } else {
      update((await client.post(`${root}/renders/${o.order_id}/${action}`)).data);
      await reload();
    }
  });
}
</script>

<template>
  <fieldset :disabled="busy" class="jobs rounded-xl bg-slate-50 p-3 space-y-3">
    <div class="flex items-center justify-between">
      <strong>{{ tx("离线模拟 · 仅占测试额度") }}</strong>
      <button @click="run(reload)">{{ tx("刷新订单") }}</button>
    </div>
    <div class="flex flex-wrap gap-2">
      <select v-model="sid" :aria-label="tx('报价场景')">
        <option v-for="(s,i) in scenes" :key="s.id" :value="s.id">{{ i+1 }} · {{ txServer(s.name) }}</option>
      </select>
      <select v-model="scope" :aria-label="tx('生成范围')">
        <option value="refresh">{{ tx("仅更新过期") }}</option><option value="new">{{ tx("新出一版") }}</option>
      </select>
      <select v-model="transition" :aria-label="tx('场间转场')">
        <option value="cut">{{ tx("硬切") }}</option><option value="fade">{{ tx("场间淡入淡出") }}</option>
      </select>
    </div>
    <div class="flex gap-3">
      <button @click="quote(false)">{{ tx("逐镜与整场报价") }}</button>
      <button @click="quote(true)">{{ tx("当前编排合成报价") }}</button>
    </div>
    <p v-if="error" role="alert" class="text-amber-800">{{ error }}</p>
    <p v-if="combined">{{ tx("两路合计 {0} · {1}", [money(combined.total_cny), combined.affordable ? tx("需分别确认") : tx("两路合计超预算")]) }}</p>
    <p v-if="combined?.shared_cny" class="text-xs">{{ tx("合计已扣除共用首帧及评审 {0}，首路完成后请重新报价。", [money(combined.shared_cny)]) }}</p>
    <div v-if="items.length" class="grid gap-2" :class="{ 'sm:grid-cols-2': items.length === 2 }">
      <section v-for="{ mode, quote: q, unavailable, request } in items" :key="mode" class="rounded-lg border bg-white p-3 space-y-2">
        <strong>{{ modes[mode] }}{{ mode === initialMode && sid === initialScene ? tx(" · 已规划") : "" }}</strong>
        <p v-if="unavailable">{{ txServer(unavailable) }}</p>
        <template v-if="q">
          <p v-for="(s,i) in q.steps" :key="i" class="text-xs">
            {{ s.shots.map(c => tx("镜") + c.clip_no + ' · ' + c.seconds + 's').join(' / ') }}
            {{ s.reuse ? tx("复用") : sources[s.source] }} {{ money(s.cost_cny) }}
          </p>
          <p v-if="mode === 'whole_scene'" class="text-xs">{{ tx("整场单文件，内部时间为估计") }}</p>
          <div class="grid grid-cols-2 text-xs text-slate-600 gap-1">
            <span v-for="(cost,kind) in q.breakdown_cny" :key="kind">{{ parts[kind] }} {{ money(cost) }}</span>
          </div>
          <p class="text-xs">{{ tx("已完成 {0} · 预留 {1}", [money(q.history_cny), money(q.reserved_cny)]) }}</p>
          <button class="confirm" :disabled="!q.affordable || active" @click="confirmOrder(q, request)">
            {{ q.affordable ? tx("确认") + modes[mode] + tx("上限") : tx("余额不足") }} {{ money(q.total_cny) }}
          </button>
        </template>
      </section>
    </div>
    <div v-if="orders.length" class="max-h-64 overflow-y-auto space-y-2">
      <article v-for="o in orders" :key="o.order_id" class="border-t pt-2 space-y-1">
        <div class="flex flex-wrap items-center gap-2">
          <strong>{{ modes[o.quote.mode] }} · {{ states[o.status] }}</strong>
          <span v-if="o.quote.scene_id" class="text-xs">{{ txServer(scenes.find(s => s.id === o.quote.scene_id)?.name || '') || tx("历史场景") }}</span>
          <span class="text-xs">{{ tx("修订 {0} · {1}", [o.revision, o.order_id.slice(0,8)]) }}</span>
          <button v-if="o.status === 'completed' && !o.quote?.parent_hold" :disabled="active" @click="change(o, 'select')">{{ tx("免费选用") }}</button>
          <span v-else-if="o.quote?.parent_hold" class="text-xs text-slate-500">{{ tx("实验批次子单（只读溯源）") }}</span>
          <button v-if="o.status === 'pending'" @click="change(o, 'resume')">{{ tx("查询原任务") }}</button>
          <button v-if="['queued','running','pending'].includes(o.status)" :disabled="o.cancel_requested" @click="change(o, 'cancel')">{{ o.cancel_requested ? tx("已申请取消") : tx("取消后续动作") }}</button>
        </div>
        <p v-if="o.error" class="text-amber-800">{{ txServer(o.error ?? "") }}</p>
        <p v-if="o.settled_cny != null" class="text-xs">{{ tx("结算 {0} · 释放 {1} · 待核实 {2}", [money(o.settled_cny), money(o.released_cny ?? 0), money(o.unverified_cny ?? 0)]) }}</p>
        <div class="flex gap-2 flex-wrap">
          <template v-for="a in o.actions" :key="a.key">
            <a v-if="a.media" :href="mediaUrl(a.media.asset_id)" target="_blank" rel="noopener" class="text-blue-700 underline">{{ a.kind === 'post' ? tx("预览成片") : tx("预览") + parts[a.kind] + ' ' + (a.step + 1) }}</a>
          </template>
        </div>
        <details class="text-xs">
          <summary class="cursor-pointer">{{ tx("动作回执 · 上限 {0}", [money(o.quote.total_cny)]) }}</summary>
          <p v-for="a in o.actions" :key="a.key">{{ parts[a.kind] }} · {{ states[a.state] }} {{ a.amount_cny != null ? money(a.amount_cny) : '' }}</p>
        </details>
      </article>
    </div>
  </fieldset>
</template>

<style scoped>
.jobs button, .jobs select { border: 1px solid theme("colors.neutral.300"); border-radius: 2px; padding: .35rem .55rem; background: theme("colors.white"); max-width: 100%; }
.jobs button:hover { border-color: theme("colors.blue.600"); }
.jobs button.confirm { background: theme("colors.blue.700"); color: theme("colors.white"); }
.jobs button:disabled { opacity: .55; cursor: default; }
</style>
