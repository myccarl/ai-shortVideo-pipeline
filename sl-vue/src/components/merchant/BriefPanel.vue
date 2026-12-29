<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import { tx } from "@/i18n";
import type { Merchant, Order } from "@/api/merchant";
import type { Action, Draft } from "@/api/brief";
import { actionNames, blankShots, clone, statusNames, useBrief } from "./brief";
import BriefFacts from "./BriefFacts.vue";
import BriefReview from "./BriefReview.vue";
import BriefStory from "./BriefStory.vue";

const props = defineProps<{ order: Order; shop: Merchant }>();
const emit = defineEmits<{ back: [] }>();
const {
  live, draft, busy, task, view, checked, confirming, cancelling, history, grants, media, notice, error,
  reload, dirty, readonly, pending, recovery, absent, preview, showHistory, submit, upload, load, verify,
  acknowledge, retry,
} = useBrief(props.shop, props.order);
type Page = "facts" | "shots" | "review" | "archive";
const page = ref<Page>("facts");
const start = ref<HTMLElement>();
const leaving = ref(false);
const plan = computed(() => view.value ?? (!dirty.value ? live.value : undefined));
const mayConfirm = computed(() => !!view.value?.can_confirm && (!live.value || live.value.status !== "confirmed" || dirty.value));
const changed = computed(() => live.value?.status === "stale" || live.value?.changed);
const goTop = () => nextTick(() => start.value?.scrollIntoView?.({ block: "start" }));
function resetChecks() {
  checked.value = { script_checked: false, scope_checked: false, budget_checked: false };
  confirming.value = cancelling.value = false;
}
function go(target: Page) {
  resetChecks();
  history.value = undefined;
  page.value = target;
  void goTop();
}
watch(live, value => { if (value) go(value.version || value.readonly || props.shop.readonly ? "review" : "facts"); });
watch([error, pending, notice], () => {
  if (error.value || pending.value || notice.value) void goTop();
});
async function inspect() {
  if (await preview()) go("review");
}
async function write(action: Action) {
  if (await submit(action)) go("review");
}
function canLeave() {
  if (!dirty.value || pending.value?.type === "brief" || !draft.value || discardRequested) return true;
  leaving.value = true;
  void goTop();
  return false;
}
let discardRequested = false;
function discard() {
  discardRequested = true;
  emit("back");
  discardRequested = false;
}
defineExpose({ canLeave });

// Do not submit hidden, off-path inputs. Returning to a tab restores unsaved work.
let otherPath: Draft | undefined;
function choosePath(path: Draft["path"]) {
  const d = draft.value;
  if (!d || d.path === path) return;
  const last = otherPath;
  otherPath = clone(d);
  d.path = path;
  if (path === "existing") {
    Object.assign(d, {
      product: props.order.fields.product, audience: "", moment: "",
      shots: [], price_card: false, card_ms: 0, transition_ms: 0, tail_ms: 0, voice_grant_id: "", voice_mode: "",
      existing_ref: last?.existing_ref || "", existing_verified: false, existing_grant_id: last?.existing_grant_id || "",
      existing_duration_ms: last?.existing_duration_ms || 0,
    });
  } else {
    Object.assign(d, {
      product: last?.product ?? props.order.fields.product, audience: last?.audience ?? props.shop.profile.audience,
      moment: last?.moment || "",
      existing_ref: "", existing_grant_id: "", existing_verified: false, existing_duration_ms: 0,
      shots: last?.shots.length === 3 ? last.shots.map(s => ({ ...s, verified: false })) : blankShots(), voice_mode: last?.voice_mode || "",
      voice_grant_id: last?.voice_grant_id || "", price_card: !!last?.price_card, card_ms: last?.card_ms || 0,
      transition_ms: last?.transition_ms || 0, tail_ms: last?.tail_ms || 0,
    });
  }
}
watch(live, () => { otherPath = undefined; });
</script>

<template>
  <section ref="start" class="sheet scroll-mt-20" data-testid="brief-panel">
    <header class="flex flex-wrap gap-3 items-center justify-between">
      <div>
        <p class="hint">{{ order.fields.product || tx("未命名单品") }} · {{ order.id }} · v{{ order.revision }}</p>
        <h2 class="mt-1">{{ tx("门店简报与脚本") }}</h2>
      </div>
      <div v-if="live" class="text-right text-xs space-y-1">
        <p :class="changed ? 'text-amber-700' : 'text-gold-700'">
          v{{ live.version }} · {{ statusNames[live.status] }}
        </p>
        <p v-if="dirty">{{ tx("有未保存的更改") }}</p>
      </div>
    </header>
    <p class="hint">{{ tx("手工填写与预览不消耗积分。确认脚本不会购买制作服务、外发或代替客户终审。") }}</p>
    <p v-if="error" role="alert" class="text-rose-700">
      {{ error }}
      <button v-if="reload" class="underline" type="button" @click="emit('back')">{{ tx("返回工单") }}</button>
      <button v-else-if="!live && !busy" class="underline" type="button" @click="load">{{ tx("重新读取") }}</button>
    </p>
    <div v-if="leaving" role="alert" class="caution flex flex-wrap items-center gap-2">
      <span>{{ tx("还有未保存的简报内容。") }}</span>
      <button class="muted" type="button" @click="leaving = false">{{ tx("继续编辑") }}</button>
      <button class="muted" type="button" @click="discard">{{ tx("放弃更改并返回") }}</button>
    </div>
    <p v-if="notice" role="status" class="text-emerald-700">{{ notice }}</p>
    <p v-if="task || (pending?.sending && !shop.readonly)" role="status" class="hint">
      {{ pending?.sending ? tx("正在保存…") : tx("正在读取…") }}
    </p>
    <div v-else-if="pending && !shop.readonly" role="alert" class="caution space-y-2" data-testid="brief-pending">
      <p>{{ tx("保存结果待核对。重试会使用原请求号和原内容。") }} {{ pending.body.request_id }}</p>
      <p v-if="!pending.persisted">{{ tx("会话存储不可用。请在本页重试，刷新会丢失请求号。") }}</p>
      <button class="muted" type="button" @click="retry">{{ tx("用原请求重试") }}</button>
    </div>
    <div v-else-if="recovery" role="alert" class="caution space-y-2">
      <p>{{ tx("上一次保存结果待核对") }} · {{ recovery }}</p>
      <button class="muted" type="button" @click="verify">{{ tx("重新核对") }}</button>
      <template v-if="absent">
        <p>{{ tx("尚无匹配记录，原请求可能仍在处理中。请先核实，避免重复开单。") }}</p>
        <button class="muted" type="button" @click="acknowledge">{{ tx("已人工核实未保存，继续操作") }}</button>
      </template>
    </div>
    <fieldset v-if="live && draft && !reload" :disabled="busy || leaving" class="min-w-0 space-y-5">
      <p v-if="changed" class="caution">{{ tx("事实、素材或许可有变动。请核实后预览新版本，旧确认不再适用。") }}</p>
      <nav class="flex flex-wrap gap-1 border-b border-neutral-200" :aria-label="tx('门店简报与脚本')">
        <template v-if="!readonly">
          <button type="button" :aria-current="page === 'facts'" @click="go('facts')">{{ tx("需求与事实") }}</button>
          <button type="button" :aria-current="page === 'shots'" @click="go('shots')">
            {{ draft.path === 'story' ? tx("三镜脚本") : tx("已有成片来源") }}
          </button>
        </template>
        <button type="button" :aria-current="page === 'review'" @click="go('review')">{{ tx("核对与确认") }}</button>
        <button v-if="live.history.length" type="button" :aria-current="page === 'archive'" @click="go('archive')">{{ tx("历史版本") }}</button>
      </nav>
      <template v-if="!readonly && page === 'facts'">
        <div class="flex gap-2 flex-wrap">
          <button type="button" class="path" :aria-pressed="draft.path === 'story'" @click="choosePath('story')">{{ tx("新写三镜") }}</button>
          <button type="button" class="path" :aria-pressed="draft.path === 'existing'" @click="choosePath('existing')">{{ tx("补录已有成片") }}</button>
        </div>
        <div v-if="draft.path === 'story'" class="fields split">
          <label>{{ tx("想推什么") }}<input v-model="draft.product" name="brief-product" maxlength="120" /></label>
          <label>{{ tx("想让谁看到") }}<input v-model="draft.audience" name="audience" maxlength="500" /></label>
          <label>{{ tx("最想拍哪一幕") }}<input v-model="draft.moment" name="moment" maxlength="500" /></label>
        </div>
        <p v-else class="hint">{{ tx("主推内容") }} · {{ order.fields.product || tx("未命名单品") }}</p>
        <BriefFacts v-model="draft" :order="order" :grants="grants" :store-name="live.store_name" />
      </template>
      <BriefStory v-else-if="!readonly && page === 'shots'" v-model="draft" :media="media"
        :order-id="order.id" :grants="grants" @upload="upload" />
      <template v-else-if="page === 'archive'">
        <div class="flex flex-wrap gap-2">
          <button v-for="entry in live.history" :key="entry.version" type="button" class="path"
            :aria-pressed="history?.version === entry.version" @click="showHistory(entry.version)">
            v{{ entry.version }} · {{ actionNames[entry.action] }} · {{ entry.actor_id }} · {{ entry.at.slice(0, 10) }}
          </button>
        </div>
        <BriefReview v-if="history" :result="history" :media="[]" />
      </template>
      <template v-else-if="page === 'review'">
        <BriefReview v-if="plan" :result="plan" :media="media" />
        <p v-else class="hint">{{ tx("内容有变动，请重新核对预览。") }}</p>
        <template v-if="!readonly">
          <div v-if="confirming && mayConfirm" class="p-4 border border-gold-700 space-y-4">
            <h3>{{ tx("确认这一版脚本") }}</h3>
            <label class="check"><input v-model="checked.script_checked" type="checkbox" name="script_checked" />{{ tx("已核实文案、卖点、价格及总时长") }}</label>
            <label class="check"><input v-model="checked.scope_checked" type="checkbox" name="scope_checked" />{{ tx("已核实本单选用素材及许可范围") }}</label>
            <label class="check"><input v-model="checked.budget_checked" type="checkbox" name="budget_checked" />{{ tx("已核实制作上限 ¥{0}，不授权扣费", [order.fields.budget_cny]) }}</label>
            <div class="flex gap-2 flex-wrap">
              <button type="button" class="primary" data-testid="brief-confirm" :disabled="!Object.values(checked).every(Boolean)" @click="write('confirm')">{{ tx("确认这一版脚本") }}</button>
              <button type="button" class="muted" @click="resetChecks">{{ tx("暂不确认") }}</button>
            </div>
          </div>
          <div v-else-if="cancelling" class="caution space-y-2">
            <p>{{ tx("取消确认后保留历史版本，制作前须重新确认。") }}</p>
            <button type="button" class="muted" data-testid="brief-cancel" @click="write('cancel')">{{ tx("确定取消确认") }}</button>
            <button type="button" class="muted" @click="resetChecks">{{ tx("返回") }}</button>
          </div>
        </template>
      </template>
      <footer v-if="!readonly && page !== 'archive' && !confirming && !cancelling" class="flex-wrap">
        <button v-if="page === 'facts'" class="primary" type="button" @click="go('shots')">{{ draft.path === 'story' ? tx("填写三镜") : tx("填写原稿来源") }}</button>
        <template v-if="page === 'review' && view">
          <button v-if="mayConfirm" type="button" class="primary" @click="confirming = true">{{ tx("确认脚本") }}</button>
          <button v-if="dirty || !live.version || changed" type="button" class="muted" data-testid="brief-save" @click="write('save')">{{ tx("保存草稿") }}</button>
        </template>
        <button v-if="page === 'review' && !dirty && live.status === 'confirmed'" class="muted" type="button" @click="cancelling = true">
          {{ tx("取消确认") }}
        </button>
        <button v-else class="muted" type="button" data-testid="brief-preview" @click="inspect">
          {{ view ? tx("重新预览") : tx("核对并预览") }}
        </button>
        <button v-if="page === 'review'" type="button" class="muted" @click="go('facts')">{{ tx("返回编辑") }}</button>
      </footer>
    </fieldset>
  </section>
</template>

<style scoped>
nav button { @apply px-3 py-3 border-b-2 border-transparent text-neutral-600 hover:text-neutral-900; }
nav button[aria-current="true"] { @apply text-gold-700 border-gold-700; }
.path { @apply px-3 py-2 border border-neutral-200 text-neutral-600 hover:bg-neutral-50; }
.path[aria-pressed="true"] { @apply border-gold-700 bg-neutral-50 text-gold-700; }
</style>
