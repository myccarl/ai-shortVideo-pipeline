<script setup lang="ts">
import { tx } from "@/i18n";
import { computed, nextTick, ref, watch } from "vue";
import { inviteReviewer, recordReview, revokeReview, type OrderVersions, type ReviewRound, type Version } from "@/api/commercial";
import { randomKey, reviewDate, when } from "@/review/notes";
import { canvasRoute, handlingNames, problem, spanLabel } from "./labels";
import DeliveryDesk from "./DeliveryDesk.vue";
import MediaAsset from "./MediaAsset.vue";

const props = defineProps<{ product:string; rounds?: number | null; state: OrderVersions; versions: Version[]; loading: boolean }>();
const emit = defineEmits<{ refresh: [] }>();
const active = computed(() => props.state.reviews?.find(r => r.id === props.state.active_review_id));
const selected = ref(active.value?.version || props.versions[0].version);
const version = computed(() => props.versions.find(v => v.version === selected.value)!);
const reviewers = computed(() => props.state.reviewers?.[selected.value] || []);
const previousId = ref("");
const available = computed(() => new Set(props.versions.filter(v => v.available).map(v => v.version)));
function canResend(r: ReviewRound, v: Version) {
  return r.feedback && (!active.value || active.value.id === r.id) && r.version < v.version && v.available &&
    props.state.reviewers?.[v.version]?.includes(r.reviewer) && props.state.reviewers?.[r.version]?.includes(r.reviewer) &&
    available.value.has(r.version);
}
const comparisons = computed(() => props.state.reviews?.filter(r => canResend(r, version.value)) ?? []);
const form = ref<HTMLFieldSetElement>();
async function resend(r: ReviewRound) {
  selected.value = props.versions.find(v => canResend(r, v))!.version;
  previousId.value = r.id;
  await nextTick();
  form.value?.scrollIntoView({ block: "nearest" });
}
const previous = computed(() => comparisons.value.find(r => r.id === previousId.value));
watch(comparisons, rows => {
  if (!previous.value) previousId.value = active.value ? rows[0]?.id ?? "" : "";
}, { immediate: true });
const reviewer = ref("");
const hours = ref(72);
const message = ref("");
const key = ref("");
const created = ref("");
const link = computed(() => {
  if (!key.value || active.value?.id !== created.value) return "";
  return new URL("review.html#" + created.value + "." + key.value, location.href).href;
});
const busy = ref(false);
const error = ref("");
const copied = ref(false);
const player = ref<InstanceType<typeof MediaAsset>>();
const expanded = ref(false);
const preview = ref(false);
const evidence = ref("");
const offline = ref("");
const offlineId = ref("");
watch(reviewers, names => { if (!names.includes(reviewer.value)) reviewer.value = names[0] || ""; }, { immediate: true });
watch(() => props.state.active_review_id, () => { offline.value = evidence.value = offlineId.value = ""; });
watch([selected, () => props.state.reviews], () => {
  preview.value = !!props.state.reviews?.some(r => r.version === selected.value && r.feedback);
}, { immediate: true });
async function act(action: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  try { await action(); emit("refresh"); }
  catch (e) { error.value = problem(e).message; }
  finally { busy.value = false; }
}
function acceptFinal(id:string, token:string) {
  key.value=token;
  created.value=id;
  copied.value=false;
  form.value?.scrollIntoView({block:"nearest"});
  emit("refresh");
}
async function create() {
  const token = randomKey();
  const r = await inviteReviewer(props.state, selected.value, previous.value?.reviewer ?? reviewer.value,
    hours.value, message.value, token, randomKey(), previous.value?.id);
  key.value = token;
  created.value = r.id;
  copied.value = false;
}
async function jump(ms: number) {
  preview.value = true;
  await nextTick();
  player.value?.seek(ms);
}
async function copy() {
  try { await navigator.clipboard.writeText(link.value); copied.value = true; }
  catch { error.value = tx("请选中下方链接手动复制。"); }
}
async function record() {
  offlineId.value ||= randomKey();
  await recordReview(props.state.order_id, active.value!.id, evidence.value, offline.value, offlineId.value);
}
</script>

<template>
  <details class="review-desk" data-testid="review-desk" @toggle="expanded = ($event.target as HTMLDetailsElement).open">
    <summary>{{ tx("手机审片") }} <span v-if="active">· V{{ active.version }} {{ active.package?.approved_at ? tx("已通过终审") : active.confirmed_at ? tx("已确认修改") : active.feedback ? tx("已收意见") : tx("待反馈") }}</span></summary>
    <div class="flex items-center flex-wrap gap-3">
      <label>{{ tx("样片") }}
        <select v-model="selected" :disabled="busy">
          <option v-for="v in versions" :key="v.version" :value="v.version">V{{ v.version }}</option>
        </select>
      </label>
      <button v-if="version.available" @click="preview = !preview">{{ preview ? tx("收起样片") : tx("预览样片") }}</button>
      <button :disabled="busy || loading" @click="emit('refresh')">{{ tx("刷新意见") }}</button>
    </div>
    <MediaAsset v-if="expanded && version.available && preview"
      :key="version.project_id" ref="player" :project="version.project_id" :asset="version.assets[version.final].id"
      kind="final" :label="tx('回看 V{0}', [selected])" hide-download :revalidate="async () => version.available" @denied="emit('refresh')" />
    <fieldset ref="form" :disabled="busy || loading">
      <template v-if="active">
        <p>V{{ active.version }} · {{ active.reviewer }} · {{ tx("有效至") }} {{ reviewDate(active.expires_at) }}</p>
        <p v-if="active.message">{{ active.message }}</p>
        <template v-if="link">
          <input :aria-label="tx('审片链接')" readonly :value="link" @focus="($event.target as HTMLInputElement).select()" />
          <button class="primary" @click="copy">{{ copied ? tx("已复制") : tx("复制审片链接") }}</button>
          <a :href="link" target="_blank" rel="noreferrer" class="underline">{{ tx("打开审片页") }} ↗</a>
        </template>
        <p class="text-xs">{{ tx("链接仅在创建时显示，请仅交给指定审看人。持有链接即可看样并提交结果。") }}</p>
        <button @click="act(() => revokeReview(state.order_id, active!.id))">{{ tx("撤销链接") }}</button>
        <details v-if="!active.feedback && !active.confirmed_at && !active.package">
          <summary>{{ tx("代录线下反馈") }}</summary>
          <p>{{ tx("代录会提交本轮意见，保留经办人和依据。") }}</p>
          <input v-model="evidence" :placeholder="tx('线下记录编号')" maxlength="64" />
          <textarea v-model="offline" maxlength="1000" :placeholder="tx('客户原话')"></textarea>
          <button :disabled="!offline.trim() || !evidence.trim()" @click="act(record)">{{ tx("确认代录本轮意见") }}</button>
        </details>
      </template>
      <template v-if="version.available && reviewers.length && (!active || comparisons.length)">
        <label v-if="comparisons.length" class="block">{{ tx("对比基准") }}
          <select v-model="previousId" class="max-w-full" data-testid="compare-round">
            <option v-if="!active" value="">{{ tx("仅送审所选版本") }}</option>
            <option v-for="r in comparisons" :key="r.id" :value="r.id">
              V{{ r.version }} · {{ r.reviewer }} · {{ reviewDate(r.feedback!.submitted_at) }}
            </option>
          </select>
        </label>
        <p v-if="previous" class="text-xs">
          {{ tx("将向 {0} 展示 V{1} 和 V{2}，以及上轮意见与处理状态。", [previous.reviewer, previous.version, selected]) }}
          <span v-if="active">{{ tx("创建成功后原链接失效。") }}</span>
        </p>
        <div class="flex flex-wrap gap-4">
          <label v-if="!previous">{{ tx("指定审看人") }}
            <select v-model="reviewer"><option v-for="name in reviewers" :key="name">{{ name }}</option></select>
          </label>
          <label>{{ tx("有效小时") }} <input type="number" v-model="hours" min="1" /></label>
        </div>
        <textarea v-model="message" :aria-label="tx('给客户的说明')" :placeholder="tx('给客户的说明（选填）')" maxlength="500"></textarea>
        <p class="text-xs">{{ tx("有效期不超过素材许可和活动期限。只创建链接，由你手动分享。") }}</p>
        <button class="primary" :disabled="!(previous || reviewer) || !hours" @click="act(create)">
          {{ previous ? tx("重新送审 V{0}", [selected]) : tx("创建 V{0} 审片链接", [selected]) }}
        </button>
      </template>
      <p v-else-if="!active">{{ tx("请核对本版成片及全部相关素材的指定审看人许可。") }}</p>
    </fieldset>
    <p v-if="rounds != null && state.rounds_used" class="hint">
      {{ tx("已收意见轮数") }} · {{ state.rounds_used }} / {{ rounds }}
      <span v-if="state.rounds_used>rounds">{{ tx("已超约定轮次，请先沟通。不会自动计费。") }}</span>
    </p>
    <DeliveryDesk :product="product" v-if="state.approver" :key="selected" :state="state" :version="version"
      :hours="hours" :loading="loading || busy" @created="acceptFinal" @refresh="emit('refresh')" />
    <p v-if="error" role="alert">{{ error }}</p>
    <article v-for="r in state.reviews?.filter(r => r.version === selected)" :key="r.id" class="border-t border-neutral-200">
      <p>V{{ r.version }} · {{ r.reviewer }} · {{ reviewDate(r.created_at) }}
        {{ r.revoked ? tx("已撤销") : r.id === active?.id ? "" : tx("已过期") }}</p>
      <p v-if="r.previous_version">{{ tx("对比送审") }} · V{{ r.previous_version }} → V{{ r.version }}</p>
      <p v-if="r.confirmed_at" class="text-gold-700 font-medium" data-testid="revision-receipt">
        {{ tx("已确认 V{0} 的修改", [r.version]) }} · {{ reviewDate(r.confirmed_at) }}
      </p>
      <template v-if="r.feedback">
        <b>{{ r.feedback.source.kind === "offline" ? tx("代录 · {0} · {1}", [r.feedback.source.actor_id, r.feedback.source.evidence]) : tx("链接反馈") }}
          · {{ tx("{0} 条意见", [r.feedback.comments.length]) }} · {{ reviewDate(r.feedback.submitted_at) }}</b>
        <button v-if="versions.some(v => canResend(r, v))" :disabled="busy || loading"
          data-testid="resend" @click="resend(r)">{{ tx("用新版重新送审") }}</button>
        <div v-for="(n,i) in r.feedback.comments" :key="i" class="py-2">
          <button v-if="n.start_ms !== null && version.available" @click="jump(n.start_ms)">{{ when(n) }} ▶</button>
          <span v-else>{{ when(n) }} ·</span>
          {{ tx(n.category) }} <span v-if="n.spans.length">· {{ [...new Set(n.spans.map(spanLabel))].join(" / ") }}</span>
          <p class="whitespace-pre-wrap">{{ n.text }}</p>
          <p v-if="r.feedback.handling?.[i]?.result">{{ tx("本次变化") }} · {{ r.feedback.handling[i].result }}</p>
          <div class="flex flex-wrap gap-3 text-xs">
            <span>{{ handlingNames[r.feedback.handling?.[i]?.status ?? "pending"] }}</span>
            <RouterLink v-if="version.available" class="underline text-gold-700"
              :to="{ ...canvasRoute(version.project_id), query: { note: r.id + '.' + i } }">{{ tx("在画布中处理") }} ↗</RouterLink>
          </div>
        </div>
      </template>
    </article>
  </details>
</template>

<style scoped>
.review-desk {border:1px solid var(--color-neutral-200, #978a683d); padding:12px; overflow-wrap:anywhere}
summary {cursor:pointer; font-weight:600}
.review-desk > * + *, fieldset > * + *, article > * {margin-top:10px}
button, select, input, textarea {padding:7px 10px; border:1px solid #978a6866; border-radius:4px}
input:not([type=number]), textarea {width:100%}
input[type=number] {width:88px}
button + a {margin-left:12px}
</style>
