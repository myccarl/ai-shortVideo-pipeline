<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { tx } from "@/i18n";
import { type OrderVersions, type ReviewRound, type Version } from "@/api/commercial";
import { type Post, type Preview, prepare, issue, decide } from "@/api/delivery";
import { randomKey, reviewDate } from "@/review/notes";
import PackageCard from "@/review/PackageCard.vue";
import { problem } from "./labels";

const props = defineProps<{
  product: string;
  state: OrderVersions;
  version: Version;
  hours: number;
  loading: boolean;
}>();
const emit = defineEmits<{ refresh: []; created: [id: string, key: string] }>();
const ready = computed(
  () =>
    props.version.available &&
    props.state.approver &&
    props.state.reviewers?.[props.version.version]?.includes(props.state.approver),
);
const rounds = computed(
  () => props.state.reviews?.filter((r) => r.version === props.version.version && r.package) ?? [],
);
const active = computed(() => rounds.value.find((r) => r.id === props.state.active_review_id));
const form = ref<Post>({
  title: (props.product || props.version.title).slice(0, 120),
  caption: "",
  topics: [],
  frame_ms: 0,
  fit: "pad",
  disclosure: "",
  checklist: tx("核对价格、期限、封面裁切、话题和 AI 标识。"),
  changes: "",
});
const topics = ref("");
const time = ref(0);
const preview = ref<Preview>();
const evidence = ref("");
const code = ref("");
const kind = ref("");
const receipt = ref("");
const error = ref("");
const busy = ref(false);
const actions = computed(() => ({
  offline: tx("登记线下终审"),
  allow: tx("授权领取"),
  stop: tx("停止下载"),
  delivered: tx("登记已交付"),
  withdraw: tx("撤回终审"),
  download: tx("已请求下载"),
}));
const operation = ref<keyof typeof actions.value | "">("");
watch(
  [form, topics, time, () => props.state.revision, () => props.state.active_review_id],
  () => {
    preview.value = undefined;
  },
  { deep: true },
);
async function act(fn: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    await fn();
  } catch (e) {
    error.value = problem(e).message;
  } finally {
    busy.value = false;
  }
}
async function inspect() {
  preview.value = await prepare(props.state, props.version.version, {
    ...form.value,
    frame_ms: Math.round(time.value * 1000),
    topics: topics.value.split(/[\s#]+/).filter(Boolean),
  });
}
// Keep one attempt in memory until we get a receipt, including on network retries.
let attempt: { signature: string; key: string; pin: string; id: string } | undefined;
function retry(...fields: unknown[]) {
  const signature = JSON.stringify([props.state.revision, ...fields]);
  if (attempt?.signature !== signature)
    attempt = { signature, key: randomKey(), pin: randomKey().slice(0, 32), id: randomKey() };
  return attempt;
}
async function send() {
  const { key, pin, id } = retry(preview.value!.digest, props.hours, props.state.active_review_id);
  const r = await issue(props.state, preview.value!, key, pin, props.hours, id);
  attempt = undefined;
  code.value = pin;
  kind.value = tx("终审码");
  receipt.value = r.id;
  emit("created", r.id, key);
  preview.value = undefined;
}
async function save(r: ReviewRound, action = operation.value) {
  const request = retry(r.id, action, evidence.value);
  const pin = action === "allow" ? request.pin : "";
  await decide(props.state, r, action, evidence.value, pin, request.id);
  attempt = undefined;
  code.value = pin;
  kind.value = tx("领取码");
  receipt.value = r.id;
  operation.value = "";
  evidence.value = "";
  emit("refresh");
}
</script>

<template>
  <details class="delivery" data-testid="delivery-desk">
    <summary>{{ tx("终审与交付") }} · V{{ version.version }}</summary>
    <p class="hint">{{ tx("指定确认人") }} · {{ state.approver || "—" }}</p>
    <p v-if="!ready" class="hint">{{ tx("本版素材尚未全部允许指定确认人审看。") }}</p>
    <p v-else-if="state.unresolved" class="caution">{{ tx("请先处理本单全部批注") }} · {{ state.unresolved }}</p>
    <fieldset :disabled="busy || loading">
      <div v-if="code && receipt === active?.id" class="caution">
        <label
          >{{ kind
          }}<input
            readonly
            :value="code"
            data-testid="issued-code"
            @focus="($event.target as HTMLInputElement).select()"
        /></label>
        <p>{{ tx("验证码仅显示一次。请核实本人后通过另一渠道交给指定确认人。") }}</p>
      </div>
      <section v-if="active?.package" class="grid gap-3">
        <strong>{{ active.package.manifest.content.title }} · {{ active.package.digest.slice(0, 12) }}</strong>
        <p v-if="active.package.approved_at">
          {{ active.package.offline ? tx("线下终审已登记") : tx("已通过终审") }} ·
          {{ reviewDate(active.package.approved_at) }}
        </p>
        <p v-if="active.package.approved_at">{{ active.package.allowed ? tx("已开放下载") : tx("未开放下载") }}</p>
        <template v-if="!active.feedback">
          <label
            >{{ tx("交付操作") }}
            <select v-model="operation" data-testid="delivery-operation">
              <option value="">—</option>
              <option v-if="!active.package.approved_at" value="offline">{{ actions.offline }}</option>
              <template v-else>
                <option v-if="!active.package.allowed" value="allow">{{ actions.allow }}</option>
                <option v-else value="stop">{{ actions.stop }}</option>
                <option v-if="active.package.allowed && !active.package.delivered_at" value="delivered">
                  {{ actions.delivered }}
                </option>
                <option value="withdraw">{{ actions.withdraw }}</option>
              </template>
            </select>
          </label>
          <template v-if="operation">
            <p v-if="operation === 'offline'" class="caution">
              {{ tx("须已线下核实指定人对本版交付包的明确同意。") }}
            </p>
            <p v-if="operation === 'allow'" class="caution">{{ tx("已保存的文件无法远程收回。") }}</p>
            <label
              >{{ tx("凭证编号或原因") }}<input v-model="evidence" maxlength="64" data-testid="delivery-evidence"
            /></label>
            <button
              class="primary"
              data-testid="apply-delivery"
              :disabled="!evidence.trim()"
              @click="act(() => save(active!))"
            >
              {{ actions[operation] }}
            </button>
          </template>
        </template>
      </section>
      <details v-if="ready && !state.unresolved && state.brief_status === 'confirmed'" :open="!active">
        <summary>{{ tx("准备交付包") }}</summary>
        <div class="grid gap-3 mt-3">
          <label>{{ tx("标题") }}<input v-model="form.title" maxlength="120" /></label>
          <label>{{ tx("发布正文") }}<textarea v-model="form.caption" maxlength="2000" /></label>
          <label>{{ tx("话题（空格分隔）") }}<input v-model="topics" /></label>
          <label
            >{{ tx("AI 声明") }}<input v-model="form.disclosure" maxlength="64" data-testid="disclosure"
          /></label>
          <label>{{ tx("发布前核对") }}<textarea v-model="form.checklist" maxlength="1000" /></label>
          <label>{{ tx("本次变化") }}<textarea v-model="form.changes" maxlength="500" /></label>
          <div class="fields">
            <label
              >{{ tx("封面取帧（秒）")
              }}<input type="number" v-model="time" :max="(version.duration_ms - 1) / 1000" min="0" step="0.001"
            /></label>
            <label
              >{{ tx("封面适配")
              }}<select v-model="form.fit">
                <option value="pad">{{ tx("保留全幅") }}</option>
                <option value="crop">{{ tx("居中裁切") }}</option>
              </select></label
            >
          </div>
          <button
            data-testid="preview-package"
            :disabled="!form.title || !form.disclosure || !form.checklist"
            @click="act(inspect)"
          >
            {{ tx("核对交付包") }}
          </button>
          <template v-if="preview">
            <PackageCard :packet="preview" :covers="preview.covers" />
            <p class="caution">{{ tx("核实成片与清单后创建终审链接。原链接和下载随即失效。") }}</p>
            <button class="primary" data-testid="issue-final" :disabled="!hours || hours < 1" @click="act(send)">
              {{ tx("送交 {0} 终审（{1} 小时）", [state.approver!, hours]) }}
            </button>
          </template>
        </div>
      </details>
      <div v-for="r in rounds" :key="r.id" class="border-t border-neutral-200 pt-3">
        <p>
          {{ r.package!.manifest.content.title }} · {{ r.package!.digest.slice(0, 12) }} ·
          {{ reviewDate(r.created_at) }}
        </p>
        <p v-if="r.package!.approved_at">
          {{ r.package!.offline ? tx("线下终审已登记") : tx("已通过终审") }} ·
          {{ reviewDate(r.package!.approved_at) }}
        </p>
        <details v-if="r.package!.approved_at && r.id !== active?.id">
          <summary>{{ actions.withdraw }}</summary>
          <label>{{ tx("凭证编号或原因") }}<input v-model="evidence" maxlength="64" /></label>
          <button :disabled="!evidence.trim()" @click="act(() => save(r, 'withdraw'))">
            {{ actions.withdraw }}
          </button>
        </details>
        <p class="hint" v-for="(e, i) in r.package!.events" :key="i">
          {{ reviewDate(e.at) }} · {{ actions[e.action as keyof typeof actions] }} · {{ e.actor }}
          {{ e.evidence || e.file }}
        </p>
      </div>
    </fieldset>
    <p role="alert" class="caution" v-if="error">{{ error }}</p>
  </details>
</template>
<style scoped>
.delivery {
  padding: 14px;
  border-radius: 8px;
  background: var(--color-neutral-50);
  border: 1px solid var(--color-neutral-200);
}
.delivery fieldset {
  display: grid;
  gap: 14px;
  margin-top: 10px;
  min-width: 0;
}
.delivery button {
  padding: 9px 12px;
  border: 1px solid #978a6866;
  border-radius: 6px;
}
.delivery summary {
  font-weight: 600;
}
</style>
