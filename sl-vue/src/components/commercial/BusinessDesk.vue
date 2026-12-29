<script setup lang="ts">
import { ref, computed } from "vue";
import { tx } from "@/i18n";
import client from "@/api/client";
import type { OrderVersions } from "@/api/commercial";
import type { Order } from "@/api/merchant";
import { url, scope, options } from "@/api/delivery";
import { orderRoute, problem } from "./labels";
import { channelName, randomKey, reviewDate } from "@/review/notes";

const props = defineProps<{ state: OrderVersions }>();
const money = {
  quoted: tx("服务报价"),
  reserved: tx("预留"),
  estimated: tx("估算费用"),
  pending: tx("待核实金额"),
  spent: tx("外部实付"),
  supplier_refund: tx("供应商退款"),
  received: tx("实际收款"),
  refunded: tx("退还客户"),
  rate: tx("内部时薪"),
};
const time = { contact: tx("沟通"), production: tx("制作"), rework: tx("返工"), waiting: tx("等待客户") };
const post = {
  platform: tx("发布平台"),
  account: tx("账号代号"),
  work: tx("平台作品 ID"),
  changes: tx("实际文案、话题或封面变化"),
};
const checks = {
  unknown: tx("未检查"),
  busy: tx("平台繁忙"),
  failed: tx("检查失败"),
  rejected: tx("未通过"),
  passed: tx("已通过"),
};
const evidence = tx("凭证编号");
type Accounts = Record<keyof typeof money, string> &
  Record<keyof typeof time, number> & { checked: boolean; evidence: string };
type Publication = Record<keyof typeof post, string> & {
  check: keyof typeof checks;
  published: string;
  evidence: string;
};
type History = {
  order_id: string;
  workspace_id: string;
  actor_id: string;
  revision: number;
  from_order?: string;
  from_version?: number;
  style?: string;
  reuse?: string;
  sources?: { source_id: string }[];
  pair: string | null;
  summary: null | {
    minutes: number;
    net: string | null;
    spent: string | null;
    paid: boolean;
    contribution: string | null;
  };
  entries: { value: Accounts | Publication; actor: string; at: string; note: string; package_id: string }[];
};
const state = ref<History>();
const accounts = ref<Accounts>({
  quoted: "",
  reserved: "",
  estimated: "",
  pending: "",
  spent: "",
  supplier_refund: "",
  received: "",
  refunded: "",
  rate: "",
  contact: 0,
  production: 0,
  rework: 0,
  waiting: 0,
  checked: false,
  evidence: "",
});
const publication = ref<Publication>({
  platform: "",
  account: "",
  work: "",
  published: "",
  check: "unknown",
  evidence: "",
  changes: "",
});
const product = ref("");
const reuse = ref("");
const note = ref("");
const busy = ref(false);
const error = ref("");
const saved = ref(false);
const next = ref("");
const path = computed(() => url(props.state));
const package_id = computed(() => props.state.approved_package_id);
const labels: Record<string, string> = {
  ...money,
  ...time,
  ...post,
  check: tx("平台检查"),
  published: tx("实际发布时间"),
  evidence,
  checked: tx("已核对"),
};
const shown = (k: string, v: unknown) =>
  typeof v === "boolean"
    ? v
      ? tx("已核对")
      : tx("待核实")
    : k === "check"
      ? checks[v as keyof typeof checks]
      : k === "published"
        ? reviewDate(String(v))
        : k === "platform" ? channelName(String(v)) : v;
async function run(action: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  saved.value = false;
  try {
    await action();
  } catch (e) {
    error.value = problem(e).message;
  } finally {
    busy.value = false;
  }
}
function receive(data: History) {
  if (
    data.workspace_id !== props.state.workspace_id ||
    data.actor_id !== props.state.actor_id ||
    data.order_id !== props.state.order_id
  )
    throw Error();
  state.value = data;
}
async function load() {
  receive((await client.get<History>(path.value + "/business", options())).data);
  const prior = state
    .value!.entries.slice()
    .reverse()
    .find((e) => "received" in e.value);
  if (prior) accounts.value = { ...(prior.value as Accounts) };
}
let attempt = "",
  request = "";
function command(payload: object) {
  const signature = JSON.stringify(payload);
  if (signature !== attempt) {
    request = randomKey();
    attempt = signature;
  }
  return { ...scope(props.state, request), ...payload };
}
async function save(publish: boolean) {
  const value = publish
    ? { ...publication.value, published: new Date(publication.value.published).toISOString() }
    : accounts.value;
  const data = command({
    value,
    package_id: publish ? package_id.value : "",
    sequence: state.value!.entries.length,
    note: note.value,
  });
  receive((await client.post<History>(path.value + "/business", data, options())).data);
  note.value = "";
  saved.value = true;
}
async function repeat() {
  const data = command({ product: product.value, reuse: reuse.value, package_id: package_id.value });
  next.value = (await client.post<Order>(path.value + "/repeat", data, options())).data.id;
}
</script>

<template>
  <details data-testid="business" @toggle="($event.target as HTMLDetailsElement).open && !state && run(load)">
    <summary>{{ tx("发布、收支与复购") }}</summary>
    <p v-if="error" role="alert" class="caution">{{ error }}</p>
    <button class="muted my-3" :disabled="busy" @click="run(load)">{{ tx("刷新记录") }}</button>
    <fieldset v-if="state" :disabled="busy" class="space-y-4">
      <p v-if="state.from_order">
        <RouterLink class="underline" :to="orderRoute(state.from_order)"
          >{{ tx("上一单") }} · {{ state.from_order }} V{{ state.from_version }}</RouterLink
        >
        · {{ state.style }} · {{ state.reuse }} · {{ state.sources?.map((s) => s.source_id).join(" / ") }}
        <span class="block hint">{{ tx("素材编号仅供参考，使用前须重新登记许可。") }}</span>
      </p>
      <div v-if="state.summary" class="grid gap-2 border-l-2 border-gold-500 pl-3">
        <strong
          >{{ tx("净实收") }} {{ state.summary.net ? "¥" + state.summary.net : "—" }} · {{ tx("外部净实付") }}
          {{ state.summary.spent ? "¥" + state.summary.spent : "—" }} · {{ state.summary.minutes }} {{ tx("min") }}</strong
        >
        <span
          >{{ tx("单笔贡献估算") }} ·
          {{ state.summary.contribution == null ? tx("待核实") : "¥" + state.summary.contribution }}</span
        >
        <span v-if="state.pair != null">{{ tx("两单累计") }} · ¥{{ state.pair }}</span>
      </div>
      <details>
        <summary>{{ tx("收支与工时") }}</summary>
        <p class="hint">
          {{ tx("填写本单累计值。每次保存保留旧记录，未知金额留空，确认免费填 0。等待时间单列。") }}
        </p>
        <div class="fields split my-3">
          <label v-for="(label, k) in money" :key="k"
            >{{ label }} · ¥
            <input type="text" inputmode="decimal" v-model.trim="accounts[k]" :data-testid="'money-' + k"
          /></label>
          <label v-for="(label, k) in time" :key="k"
            >{{ label }} · {{ tx("min") }}<input type="number" v-model="accounts[k]" min="0"
          /></label>
          <label>{{ evidence }}<input v-model="accounts.evidence" data-testid="bill-proof" /></label>
          <label>{{ tx("备注") }}<input v-model="note" /></label>
        </div>
        <label class="check my-3"
          ><input type="checkbox" v-model="accounts.checked" />{{ tx("收款、退款、支出与工时已核对完整") }}</label
        >
        <button class="primary" data-testid="save-accounts" @click="run(() => save(false))">
          {{ tx("保存收支记录") }}
        </button>
      </details>
      <template v-if="package_id">
        <details>
          <summary>{{ tx("登记实际发布") }}</summary>
          <p class="hint">{{ tx("仅登记获准记录的发布证据，不会自动发帖。") }}</p>
          <div class="fields my-3">
            <label v-for="(label, k) in post" :key="k"
              >{{ label }}<input v-model="publication[k]" :data-testid="'post-' + k"
            /></label>
            <label>{{ tx("实际发布时间") }}<input type="datetime-local" v-model="publication.published" /></label>
            <label
              >{{ tx("平台检查")
              }}<select v-model="publication.check">
                <option v-for="(label, k) in checks" :key="k" :value="k">{{ label }}</option>
              </select></label
            >
            <label>{{ evidence }}<input v-model="publication.evidence" data-testid="post-proof" /></label>
          </div>
          <button
            class="primary"
            :disabled="!publication.published"
            data-testid="record-post"
            @click="run(() => save(true))"
          >
            {{ tx("保存发布记录") }}
          </button>
        </details>
        <details>
          <summary>{{ tx("同店再开一单") }}</summary>
          <div class="fields my-3">
            <label>{{ tx("新单商品") }}<input v-model="product" data-testid="next-product" /></label>
            <label>{{ tx("复用的风格与步骤") }}<input v-model="reuse" /></label>
          </div>
          <p class="hint">{{ tx("只引用风格和仍有效的素材编号。新单需重新确认价格、期限、授权和预算。") }}</p>
          <RouterLink v-if="next" :to="orderRoute(next)" class="underline" data-testid="repeat-link"
            >{{ tx("打开新工单") }} · {{ next }}</RouterLink
          >
          <button
            v-else
            class="primary"
            :disabled="!product.trim()"
            data-testid="repeat-order"
            @click="run(repeat)"
          >
            {{ tx("创建复购草稿") }}
          </button>
        </details>
      </template>
      <p v-if="saved" role="status">{{ tx("已保存") }}</p>
      <details v-for="item in state.entries.slice().reverse()" :key="item.at">
        <summary>
          {{ reviewDate(item.at) }} · {{ "received" in item.value ? tx("收支与工时") : tx("登记实际发布") }} ·
          {{ item.actor }}
        </summary>
        <p>{{ item.note }} {{ item.package_id.slice(0, 12) }}</p>
        <div class="grid gap-2 sm:grid-cols-3">
          <span v-for="(v, k) in item.value" :key="k">{{ labels[k] }} · {{ v === "" ? "—" : shown(k, v) }}</span>
        </div>
      </details>
    </fieldset>
  </details>
</template>
