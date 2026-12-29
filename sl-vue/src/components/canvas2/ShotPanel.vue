<script setup lang="ts">
import { tx, txServer } from "@/i18n";
// 画布底部浮动面板：选中某个镜头的节点后，在这里改文案、按预设重拍、挑版本。
// 没生成的镜头改文案；正在审核的镜头重拍 / 换版本 / 通过；
// 已通过的镜头（审核中排在前面的，或成片之后的任意镜头）可以单独重拍、换版本，不回退审核进度。
import { computed, reactive, ref, watch } from "vue";
import ApprovalNotice from "./ApprovalNotice.vue";
import TakeBudgetPanel from "./TakeBudgetPanel.vue";
import TakeReceipt from "./TakeReceipt.vue";
import type { TakeConfirmation } from "@/types/web";
import { buildAuthorizedAssetUrl, productImageUrl } from "@/api/webApi";
import { usesDraft, visualOf } from "./canvasGraph";
import { QUICK_HINTS, type StudioShot } from "@/components/studio/studioTypes";
import {
  formatClipStatus,
  shotNarrationLimit,
  type ProductSubject,
  type ShotParamKey,
  type ShotParamOptions,
  type ShotParams,
  type UpdateShotPayload,
  type EditScriptPayload,
} from "@/types/web";

const props = defineProps<{
  shot: StudioShot;
  projectId?: string;
  subjects?: ProductSubject[];
  /** 选中的视频版本号（选中的是文案 / 首帧节点时为 null） */
  versionN: number | null;
  durations: number[];
  charsPerSec: number;
  submitting: boolean;
  /** 点「继续」要给项目预占追加多少 */
  continueExtra?: number;
  /** 下一镜是接这一镜尾帧拍的：换版本后衔接处可能会跳 */
  nextChained?: boolean;
  /** 已经出过成片：换版本后要重新合成才生效 */
  finalMade?: boolean;
  canGrab?: boolean;
  /** 这个模型能先拍样片 */
  drafts?: boolean;
  /** 景别 / 角度构图 / 运镜的可选项（来自 /options） */
  shotParamOptions?: ShotParamOptions;
}>();

const emit = defineEmits<{
  (e: "veto", value: boolean): void;
  (e: "save", payload: UpdateShotPayload): void;
  (e: "edit-script", payload: EditScriptPayload): void;
  (e: "regenerate", note: string, candidates: number): void;
  (e: "reshoot", note: string, candidates: number): void;
  (e: "rechain", candidates: number): void;
  (e: "continue"): void;
  (e: "use-version", n: number): void;
  (e: "compare"): void;
  /** 从正在看的这一版里截一帧 */
  (e: "grab", version: number): void;
  /** 只重拍正在看的这一版里的几秒 */
  (e: "part", version: number): void;
  (e: "unpick"): void;
  (e: "finals"): void;
  (e: "purchase", note: string, candidates: number, confirmation: TakeConfirmation): void;
  (e: "present", index: number, stage: "video", order: number[]): void;
  (e: "close"): void;
}>();

/** 一次出几版；每版都按单价计费 */
const CANDIDATE_CHOICES = [1, 2, 3, 4] as const;

const draft = reactive({ narration: "", visual: "", duration: 5, refs: [] as string[], params: {} as ShotParams });
const PARAM_KEYS: { key: ShotParamKey; label: string }[] = [
  { key: "size", label: tx("景别") },
  { key: "angle", label: tx("角度构图") },
  { key: "move", label: tx("运镜") },
];
const paramsKey = (p: ShotParams | undefined): string =>
  PARAM_KEYS.map(({ key }) => `${key}=${p?.[key] ?? ""}`).join("&");
const cleanParams = (p: ShotParams): ShotParams =>
  Object.fromEntries(Object.entries(p).filter(([, v]) => !!v)) as ShotParams;
const note = ref("");
const confirming = ref(false);
const candidates = ref(1);
const purchase = ref<{ note: string; rechain: boolean }>();
function openQuote(text: string, rechain = false) {
  if (!props.shot.raw.take_budget_enabled || !props.projectId) return false;
  purchase.value = { note: text, rechain };
  return true;
}
function confirmPurchase(confirmation: TakeConfirmation) {
  if (!purchase.value) return;
  emit("purchase", purchase.value.note, candidates.value, confirmation);
  purchase.value = undefined;
}
watch(() => [props.shot.index, props.shot.currentVersion, props.shot.isReviewing, note.value].join("|"),
  () => { purchase.value = undefined; });
const confirmingProduct = ref(false);
const confirmingPick = ref(false);
const savedRefs = computed(() => props.shot.raw.subject_refs ?? []);
const refsDirty = computed(() => draft.refs.join() !== savedRefs.value.join());

watch(
  // A background reload of unchanged project data must not erase a local selection.
  [() => props.shot.index, () => props.shot.narration, () => visualOf(props.shot), () => props.shot.duration,
    () => paramsKey(props.shot.raw.shot_params), () => savedRefs.value.join()],
  () => {
    draft.refs = [...savedRefs.value];
    draft.narration = props.shot.narration;
    draft.visual = visualOf(props.shot);
    draft.duration = props.shot.duration;
    draft.params = { ...(props.shot.raw.shot_params ?? {}) };
  },
  { immediate: true },
);
watch(
  () => props.shot.index,
  () => {
    note.value = "";
    confirming.value = false;
    confirmingRechain.value = false;
    editingScript.value = false;
    candidates.value = 1;
  },
);

const editable = computed(() => props.shot.raw.editable);
const reviewing = computed(() => props.shot.isReviewing);
const reshootable = computed(() => !reviewing.value && !!props.shot.raw.reshootable);
const canShoot = computed(() => reviewing.value || reshootable.value);
/** 在用的版本接的是上一镜旧版本的结尾，上一镜换过版本 */
const chainStale = computed(() => canShoot.value && !!props.shot.raw.chain_stale);
const confirmingRechain = ref(false);
function rechain(): void {
  if (openQuote("接上一段新的结尾画面", true)) return;
  confirmingProduct.value = false;
  if (!confirmingRechain.value) {
    confirmingRechain.value = true;
    return;
  }
  confirmingRechain.value = false;
  emit("rechain", candidates.value);
}
/** 成片之后改文案：只存文字，重做哪些、多少钱看顶部的更新清单 */
const scriptEditable = computed(() => !editable.value && !reviewing.value && !!props.shot.raw.script_editable);
const editingScript = ref(false);
const scriptDirty = computed(() => draft.narration !== props.shot.narration || draft.visual !== visualOf(props.shot));
function cancelScript(): void {
  draft.narration = props.shot.narration;
  draft.visual = visualOf(props.shot);
  editingScript.value = false;
}
function saveScript(): void {
  if (!scriptDirty.value || narrationLen.value > limit.value || !draft.visual.trim()) return;
  const payload: EditScriptPayload = {};
  if (draft.narration !== props.shot.narration) payload.narration = draft.narration;
  if (draft.visual !== visualOf(props.shot)) payload.visual_prompt = draft.visual;
  editingScript.value = false;
  emit("edit-script", payload);
}
const limit = computed(() => shotNarrationLimit(draft.duration, props.charsPerSec));
const narrationLen = computed(() => draft.narration.replace(/\s+/g, "").length);
const paramsDirty = computed(() => paramsKey(draft.params) !== paramsKey(props.shot.raw.shot_params));
const dirty = computed(
  () =>
    draft.narration !== props.shot.narration ||
    draft.visual !== visualOf(props.shot) ||
    draft.duration !== props.shot.duration ||
    paramsDirty.value || refsDirty.value,
);
const viewedVersion = computed(() => props.shot.versions.find((v) => v.n === props.versionN) ?? null);
watch(
  () => props.shot.raw.selection_tracking && viewedVersion.value
    ? [props.shot.index, viewedVersion.value.n].join("/") : "",
  key => {
    if (key && viewedVersion.value) emit("present", props.shot.index, "video", [viewedVersion.value.n]);
  },
  { immediate: true, flush: "post" },
);
const inputSummary = computed(() => {
  const n = props.versionN ?? props.shot.currentVersion;
  const inputs = props.shot.raw.versions?.find((v) => v.n === n)?.inputs;
  if (!inputs?.first_frame) return "";
  const frame = inputs.first_frame.replace(/^picked:#/, tx("挑选 #")).replace(/^chain:v/, tx("接上一镜 v")).replace(/^fresh$/, tx("新生成"));
  return [
    txServer(inputs.model || inputs.provider || ""),
    inputs.duration_sec != null && tx("{0} 秒", [Number(inputs.duration_sec.toFixed(2))]),
    tx("首帧：") + frame,
    inputs.ref_count != null && tx("参考图 ") + inputs.ref_count + tx(" 张"),
  ].filter(Boolean).join(" · ");
});
/** 在用的是样片，而且没有在看别的版本 */
const onDraft = computed(() => canShoot.value && usesDraft(props.shot) &&
  (props.versionN == null || props.versionN === props.shot.currentVersion));
/** 样片画质不够，出了正片才能补拍片段 */
const canReshootPart = computed(() => props.canGrab && canShoot.value &&
  (viewedVersion.value ?? props.shot.versions.find((v) => v.n === props.shot.currentVersion))?.tier !== "draft" && props.shot.versions.length > 0);
const canUseVersion = computed(() => canShoot.value && !!viewedVersion.value && viewedVersion.value.n !== props.shot.currentVersion);
const unitCost = computed(() => props.shot.raw.estimated_cost_cny || 0);
const cost = computed(() => unitCost.value * candidates.value);

function applyHint(h: string): void {
  if (editable.value || editingScript.value) {
    draft.visual = draft.visual ? `${draft.visual}${tx("，")}${h}` : h;
  } else {
    note.value = note.value ? `${note.value}${tx("，")}${h}` : h;
  }
}

function save(): void {
  if (!dirty.value || narrationLen.value > limit.value) return;
  const payload: UpdateShotPayload = { narration: draft.narration, visual_prompt: draft.visual, duration_sec: draft.duration };
  // Merely changing a checkbox must not copy the video prompt over a distinct image prompt.
  if (props.subjects?.length && draft.visual === visualOf(props.shot)) delete payload.visual_prompt;
  if (refsDirty.value) payload.subject_refs = [...draft.refs];
  if (paramsDirty.value) payload.shot_params = cleanParams(draft.params);
  emit("save", payload);
}

watch(
  () => [props.shot.index, props.shot.currentVersion, reviewing.value, cost.value, candidates.value,
    props.shot.raw.subject_stale?.join(), props.shot.raw.character_stale, props.subjects?.map((p) => p.latest_version).join()].join("|"),
  () => { confirmingProduct.value = confirmingPick.value = false; },
);

const GROUPS: { product: boolean; legend: string }[] = [
  { product: true, legend: tx("用到的商品 · 也可以在画面描述里写 @商品标题") },
  { product: false, legend: tx("场景和道具 · 也可以在画面描述里写 @名称") },
];
const refGroups = computed(() => GROUPS
  .map((g) => ({ ...g, items: (props.subjects ?? []).filter((p) => (p.kind === "product") === g.product) }))
  .filter((g) => g.items.length));
const isMaterial = (id: string): boolean => id.startsWith("m_");
const staleProducts = computed(() => !!props.shot.raw.subject_stale?.some((id) => !isMaterial(id)));
const staleMaterials = computed(() => !!props.shot.raw.subject_stale?.some(isMaterial));
const staleAsset = computed(() =>
  [staleProducts.value && tx("商品图"), props.shot.raw.character_stale && tx("定妆照")].filter(Boolean).join(tx("和")));

function replaceProduct(): void {
  // 重拍时商品、角色、场景和道具都会取最新的图，这里只是记录原因（发给后端的固定说明，不翻译）
  const reason = staleProducts.value ? "换成商品的新图" : props.shot.raw.character_stale ? "换成角色的新定妆照" : "按新的场景和道具重拍";
  if (openQuote(reason)) return;
  if (!confirmingProduct.value) {
    confirming.value = confirmingRechain.value = false;
    confirmingProduct.value = true;
    return;
  }
  confirmingProduct.value = false;
  if (reviewing.value) emit("regenerate", reason, candidates.value);
  else emit("reshoot", reason, candidates.value);
}

/** 挑好、还没拍进去的首帧 */
const nextFrame = computed(() => canShoot.value && props.shot.raw.frame_pick_next
  ? props.shot.raw.frame_options?.find((o) => o.n === props.shot.raw.frame_pick) ?? null : null);
function shootFromFrame(): void {
  const reason = "从选定的首帧重拍"; // 发给后端的固定说明，不翻译
  if (openQuote(reason)) return;
  if (!confirmingPick.value) {
    confirmingPick.value = true;
    return;
  }
  confirmingPick.value = false;
  if (reviewing.value) emit("regenerate", reason, candidates.value);
  else emit("reshoot", reason, candidates.value);
}

function regenerate(): void {
  confirmingProduct.value = false;
  if (!note.value.trim() || openQuote(note.value.trim())) return;
  if (!confirming.value) {
    confirming.value = true;
    return;
  }
  confirming.value = false;
  if (reviewing.value) emit("regenerate", note.value.trim(), candidates.value);
  else emit("reshoot", note.value.trim(), candidates.value);
  note.value = "";
}
</script>

<template>
  <div
    class="cv-panel w-full max-w-[680px] max-h-[60vh] overflow-y-auto p-3.5 space-y-2.5"
    data-testid="cv-panel"
    @keydown.stop
  >
    <div class="relative flex flex-wrap items-center gap-2 pr-9 text-xs text-neutral-500">
      <span class="whitespace-nowrap font-serif text-xl text-neutral-900">{{ tx("镜头 {0}", [shot.no]) }}</span>
      <span>{{ formatClipStatus(shot.status) }}</span>
      <span v-if="viewedVersion">{{ tx("· 查看 v{0}", [viewedVersion.n]) }}<template v-if="viewedVersion.n === shot.currentVersion">{{ tx("（当前）") }}</template></span>
      <button
        v-if="canGrab && shot.versions.length"
        type="button" :disabled="submitting"
        class="ml-auto border border-gold-500 px-3 py-1 text-neutral-800 hover:bg-gold-100 disabled:opacity-40"
        data-testid="cv-grab"
        @click="emit('grab', viewedVersion?.n ?? shot.currentVersion)"
      >{{ tx("截一帧") }}</button>
      <button
        v-if="canReshootPart"
        type="button" :disabled="submitting"
        class="border border-gold-500 px-3 py-1 text-neutral-800 hover:bg-gold-100 disabled:opacity-40"
        data-testid="cv-part"
        @click="emit('part', viewedVersion?.n ?? shot.currentVersion)"
      >{{ tx("重拍片段") }}</button>
      <button
        v-if="shot.versions.length > 1"
        type="button"
        :class="['px-3 py-1 rounded-sm bg-neutral-100 hover:bg-neutral-200 text-neutral-700', canGrab ? '' : 'ml-auto']"
        data-testid="cv-compare-open"
        @click="emit('compare')"
      >
        {{ tx("▦ 并排对比 {0} 版", [shot.versions.length]) }}
      </button>
      <button type="button" class="absolute right-0 top-0 h-7 w-7 rounded-full hover:bg-neutral-100" :title="tx('关闭（Esc）')" @click="emit('close')">✕</button>
    </div>

    <p v-if="inputSummary" class="text-xs text-neutral-500" data-testid="cv-inputs">{{ inputSummary }}</p>

    <!-- 还没生成：直接改文案，不花钱 -->
    <template v-if="editable">
      <div class="grid grid-cols-2 gap-3">
        <label class="block">
          <span class="text-[11px] text-neutral-500">{{ tx("旁白") }} <span :class="narrationLen > limit ? 'text-rose-600' : ''">{{ narrationLen }}/{{ limit }}</span></span>
          <textarea v-model="draft.narration" rows="3" class="mt-1 w-full rounded-xl border border-neutral-200 px-3 py-2 text-[13px] resize-none focus:outline-none focus:border-blue-600" data-testid="cv-narration" />
        </label>
        <label class="block">
          <span class="text-[11px] text-neutral-500">{{ tx("画面描述") }}</span>
          <textarea v-model="draft.visual" rows="3" class="mt-1 w-full rounded-xl border border-neutral-200 px-3 py-2 text-[13px] resize-none focus:outline-none focus:border-blue-600" data-testid="cv-visual" />
        </label>
      </div>
      <fieldset v-for="g in refGroups" :key="g.legend" class="flex flex-wrap items-center gap-2 text-xs">
        <legend class="mb-1.5 text-neutral-500">{{ g.legend }}</legend>
        <label v-for="p in g.items" :key="p.id" :class="['flex items-center gap-2 rounded-lg border p-1.5 cursor-pointer', draft.refs.includes(p.id) ? 'border-blue-600 bg-blue-50' : 'border-neutral-200']">
          <input v-model="draft.refs" type="checkbox" class="accent-blue-600" :value="p.id" :data-testid="`cv-ref-${p.id}`" />
          <img :src="productImageUrl(p.id, p.latest_version)" class="h-7 w-7 rounded object-cover" alt="" />
          <span class="max-w-32 truncate" :title="p.title">{{ p.title }}</span>
        </label>
      </fieldset>
      <div v-if="shotParamOptions" class="flex flex-wrap items-center gap-2" data-testid="cv-shot-params">
        <label v-for="p in PARAM_KEYS" :key="p.key" class="flex items-center gap-1 text-[11px] text-neutral-500">
          {{ txServer(p.label) }}
          <select
            v-model="draft.params[p.key]"
            :class="['rounded-sm border px-2.5 py-1 text-xs bg-white', draft.params[p.key] ? 'border-blue-600 text-blue-600' : 'border-neutral-200 text-neutral-700']"
            :data-testid="`cv-param-${p.key}`"
          >
            <option :value="undefined">{{ tx("自动") }}</option>
            <option v-for="o in shotParamOptions[p.key]" :key="o.value" :value="o.value">{{ txServer(o.label) }}</option>
          </select>
        </label>
      </div>
    </template>

    <!-- 成片之后：改一句旁白或画面描述，不花钱；更新清单只重做受影响的部分 -->
    <template v-else-if="scriptEditable && editingScript">
      <div class="grid grid-cols-2 gap-3" data-testid="cv-script-form">
        <label class="block">
          <span class="text-[11px] text-neutral-500">{{ tx("旁白") }} <span :class="narrationLen > limit ? 'text-rose-600' : ''">{{ narrationLen }}/{{ limit }}</span></span>
          <textarea v-model="draft.narration" rows="3" class="mt-1 w-full rounded-xl border border-neutral-200 px-3 py-2 text-[13px] resize-none focus:outline-none focus:border-blue-600" data-testid="cv-script-narration" />
        </label>
        <label class="block">
          <span class="text-[11px] text-neutral-500">{{ tx("画面描述") }}</span>
          <textarea v-model="draft.visual" rows="3" class="mt-1 w-full rounded-xl border border-neutral-200 px-3 py-2 text-[13px] resize-none focus:outline-none focus:border-blue-600" data-testid="cv-script-visual" />
        </label>
      </div>
      <p class="text-[11px] text-neutral-500 leading-4">{{ tx("只改旁白：重新配音、出字幕、合成，不重拍画面。改画面描述：重拍这一镜，以及接它结尾拍的后续镜头。保存不花钱，在顶部的更新清单里确认价格后才会执行。") }}</p>
      <div class="flex justify-end gap-2">
        <button type="button" class="px-3 py-1.5 rounded-sm text-xs hover:bg-neutral-100" @click="cancelScript">{{ tx("取消") }}</button>
        <button
          type="button"
          :disabled="submitting || !scriptDirty || narrationLen > limit || !draft.visual.trim()"
          class="px-4 py-1.5 rounded-sm bg-neutral-900 text-white text-xs disabled:opacity-40"
          data-testid="cv-script-save"
          @click="saveScript"
        >{{ tx("保存改动") }}</button>
      </div>
    </template>

    <!-- 审核中 / 已通过：说一句话重拍 -->
    <template v-else-if="canShoot">
      <textarea
        v-model="note"
        rows="2"
        :placeholder="reviewing ? tx('想怎么改？例如：人物近一点，光线暖一点') : tx('这个镜头已通过。想怎么重拍？新版本出来后挑一个换上，原版本一直保留')"
        class="w-full rounded-xl border border-neutral-200 px-3 py-2 text-[13px] resize-none focus:outline-none focus:border-blue-600"
        data-testid="cv-note"
      />
      <p v-if="reshootable && (nextChained || finalMade)" class="text-[11px] text-amber-700 leading-4" data-testid="cv-reshoot-note">
        <template v-if="nextChained">{{ tx("下一镜是接这个镜头的结尾画面拍的，换版本后会带你到下一镜，按新结尾重拍接上。") }}</template>
        <template v-if="finalMade">{{ tx("换版本后，可在顶部查看更新清单并重新合成成片。") }}</template>
      </p>
    </template>

    <p v-else class="text-[13px] text-neutral-500 leading-5">
      <template v-if="shot.status === 'locked' || shot.status === 'done'">{{ tx("这个镜头已通过。") }}</template>
      <template v-else>{{ tx("这个镜头正在排队生成，轮到它审核时可以在这里重拍。") }}</template>
    </p>

    <ApprovalNotice stage="video" :policy="shot.raw.approval?.video" @veto="emit('veto', $event)" />
    <TakeReceipt v-if="shot.raw.take_batch" :batch="shot.raw.take_batch" />
    <TakeBudgetPanel v-if="purchase && projectId && canShoot" :project-id="projectId" :index="shot.index"
      :action="reviewing ? 'regenerate' : 'reshoot'" :candidates="candidates" :note="purchase.note"
      :policy="shot.raw.approval?.video" :rechain="purchase.rechain" :drafts="drafts" :submitting="submitting" @cancel="purchase = undefined" @buy="confirmPurchase" />

    <div v-if="canShoot && shot.raw.script_stale && !editingScript" class="rounded-xl border border-amber-100 bg-amber-100 px-3 py-2 text-xs text-amber-700" data-testid="cv-script-stale">
      {{ tx("画面描述改过了，在用的这一版还是按旧描述拍的。可以在顶部的更新清单里重拍。") }}
    </div>

    <div v-if="canShoot && (staleAsset || staleMaterials)" class="flex items-center gap-2 rounded-xl border border-amber-100 bg-amber-100 px-3 py-2 text-xs text-amber-700" :data-testid="shot.raw.subject_stale?.length ? 'cv-subject-stale' : 'cv-character-stale'">
      <div class="flex-1 leading-5">
        <p v-if="staleAsset">{{ tx("这个镜头用的是旧的{0}，可以按新图重拍。", [staleAsset]) }}</p>
        <p v-if="staleMaterials">{{ tx("场景或道具有更新，这个镜头还没拍进去。") }}</p>
        <p v-if="reshootable" class="text-[11px]">{{ tx("重拍后选用新版本，才会替换当前镜头。") }}</p>
      </div>
      <button
        type="button" :disabled="submitting"
        :class="['shrink-0 rounded-sm px-3 py-1.5 text-white disabled:opacity-40', confirmingProduct ? 'bg-rose-600' : 'bg-amber-700']"
        data-testid="cv-subject-reshoot" @click="replaceProduct"
      >{{ confirmingProduct ? tx("确认重拍 {0} 版 · 约 ¥{1}", [candidates, cost.toFixed(2)]) : tx("按新图重拍") }}</button>
      <button v-if="confirmingProduct" type="button" @click="confirmingProduct = false">{{ tx("取消") }}</button>
    </div>

    <!-- 样片：满意了再出正片 -->
    <div v-if="onDraft" class="flex flex-wrap items-center gap-3 border-y border-gold-300 py-2.5 text-xs text-neutral-700" data-testid="cv-on-draft">
      <p class="min-w-0 flex-1 basis-48 leading-5">{{ finalMade ? tx("这一版是 480p 样片。满意的话，可以出 1080p 正片。") : tx("这一版是 480p 样片。全部通过、看过样片成片后，再出 1080p 正片。") }}</p>
      <button v-if="finalMade" type="button" :disabled="submitting" class="shrink-0 bg-neutral-900 px-4 py-2 text-white disabled:opacity-40" data-testid="cv-shot-finals" @click="emit('finals')">{{ tx("出正片") }}</button>
    </div>

    <!-- 挑了新首帧：下次重拍从它开始 -->
    <div v-if="nextFrame" class="flex items-center gap-3 border-y border-gold-300 py-2.5 text-xs text-neutral-700" data-testid="cv-next-frame">
      <img :src="buildAuthorizedAssetUrl(nextFrame.url)" alt="" class="h-16 w-auto shrink-0" />
      <p class="min-w-0 flex-1 leading-5">{{ tx("下次重拍从首帧 #{0} 开始。", [nextFrame.n]) }}<br />
        <button type="button" class="text-neutral-500 underline underline-offset-2" :disabled="submitting" data-testid="cv-unpick" @click="emit('unpick')">{{ tx("不用这张") }}</button>
      </p>
      <button
        type="button" :disabled="submitting" data-testid="cv-shoot-frame"
        :class="['shrink-0 px-4 py-2 text-white disabled:opacity-40', confirmingPick ? 'bg-rose-600' : 'bg-neutral-900']" @click="shootFromFrame"
      >{{ confirmingPick ? tx("确认重拍 {0} 版 · 约 ¥{1}", [candidates, cost.toFixed(2)]) : tx("从它开始重拍") }}</button>
      <button v-if="confirmingPick" type="button" @click="confirmingPick = false">{{ tx("取消") }}</button>
    </div>

    <!-- 上一镜换了版本，这一镜接的还是旧结尾 -->
    <div v-if="chainStale" class="flex items-center gap-2 rounded-xl bg-rose-100 border border-rose-100 px-3 py-2 text-[12px] text-rose-700" data-testid="cv-chain-stale">
      <span class="flex-1 leading-4">{{ tx("这一镜是接上一镜结尾画面拍的，上一镜换了版本，衔接处会跳。可以按新的结尾重拍，画面描述不变。") }}</span>
      <button
        type="button"
        :disabled="submitting"
        :class="['shrink-0 px-3 py-1.5 rounded-sm text-xs text-white disabled:opacity-40', confirmingRechain ? 'bg-neutral-900' : 'bg-rose-600']"
        data-testid="cv-rechain"
        @click="rechain"
      >
        {{ confirmingRechain ? tx("确认{0} · 约 ¥{1}", [candidates > 1 ? tx("出 {0} 版", [candidates]) : "", cost.toFixed(2)]) : tx("按新结尾重拍") }}
      </button>
      <button v-if="confirmingRechain" type="button" class="shrink-0 text-xs text-rose-600" @click="confirmingRechain = false">{{ tx("取消") }}</button>
    </div>

    <div v-if="editable || canShoot" class="flex gap-1.5 overflow-x-auto pb-0.5 [scrollbar-width:thin]">
      <button
        v-for="h in QUICK_HINTS"
        :key="h"
        type="button"
        class="shrink-0 px-2.5 py-1 rounded-sm bg-neutral-100 hover:bg-neutral-200 text-[12px] text-neutral-700"
        @click="applyHint(h)"
      >
        {{ h }}
      </button>
    </div>

    <div class="flex flex-wrap items-center gap-2 pt-1">
      <template v-if="editable">
        <select v-model.number="draft.duration" class="rounded-sm border border-neutral-200 px-3 py-1.5 text-xs bg-white" data-testid="cv-duration">
          <option v-for="d in durations" :key="d" :value="d">{{ tx("{0} 秒", [d]) }}</option>
        </select>
        <span class="text-[11px] text-neutral-500">{{ tx("改文案不花钱，生成时才用上") }}</span>
        <button
          type="button"
          :disabled="submitting || !dirty || narrationLen > limit"
          class="ml-auto px-4 py-1.5 rounded-sm bg-neutral-900 text-white text-xs disabled:opacity-40"
          data-testid="cv-save"
          @click="save"
        >
          {{ tx("保存镜头") }}
        </button>
      </template>

      <template v-else-if="canShoot && !editingScript">
        <button
          v-if="scriptEditable"
          type="button"
          :disabled="submitting"
          class="px-3 py-1.5 rounded-sm border border-neutral-300 text-xs hover:bg-neutral-50 disabled:opacity-40"
          data-testid="cv-script-edit"
          @click="editingScript = true; confirming = false"
        >
          {{ tx("改旁白 / 画面") }}
        </button>
        <button
          v-if="canUseVersion && viewedVersion"
          type="button"
          :disabled="submitting"
          class="px-3 py-1.5 rounded-sm border border-neutral-300 text-xs hover:bg-neutral-50 disabled:opacity-40"
          data-testid="cv-use-version"
          @click="emit('use-version', viewedVersion.n)"
        >
          {{ tx("改用 v{0}", [viewedVersion.n]) }}
        </button>
        <div class="flex items-center rounded-sm bg-neutral-100 p-0.5 text-xs" :title="tx('一次出几版，出完并排挑；每版单独计费')" data-testid="cv-candidates">
          <span class="pl-2 pr-1 text-neutral-500">{{ tx("出") }}</span>
          <button
            v-for="c in CANDIDATE_CHOICES"
            :key="c"
            type="button"
            :class="['w-6 h-6 rounded-full', candidates === c ? 'bg-white shadow text-neutral-900' : 'text-neutral-500']"
            @click="candidates = c; confirming = false; confirmingRechain = false"
          >
            {{ c }}
          </button>
          <span class="pl-1 pr-2 text-neutral-500">{{ tx("版") }}</span>
        </div>
        <button
          type="button"
          :disabled="submitting || !note.trim()"
          :class="['px-4 py-1.5 rounded-sm text-xs disabled:opacity-40', confirming ? 'bg-rose-600 text-white' : 'bg-neutral-900 text-white']"
          data-testid="cv-regenerate"
          @click="regenerate"
        >
          {{ confirming ? tx("确认{0} · 约 ¥{1}", [candidates > 1 ? tx("出 {0} 版", [candidates]) : tx("重拍"), cost.toFixed(2)]) : candidates > 1 ? tx("重拍 {0} 版", [candidates]) : tx("重拍一版") }}
        </button>
        <button v-if="confirming" type="button" class="px-2 py-1.5 text-xs text-neutral-500" @click="confirming = false">{{ tx("取消") }}</button>
        <button
          v-if="reviewing"
          type="button"
          :disabled="submitting"
          class="ml-auto px-4 py-1.5 rounded-sm bg-emerald-600 text-white text-xs disabled:opacity-40"
          data-testid="cv-continue"
          @click="emit('continue')"
        >
          {{ continueExtra ? tx("前面用得比预估多，追加 ¥{0} 继续 →", [continueExtra.toFixed(2)]) : tx("用当前版，继续 →") }}
        </button>
      </template>
    </div>
  </div>
</template>
