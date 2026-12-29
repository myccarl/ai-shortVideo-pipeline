import { computed, onScopeDispose, ref, shallowReactive, shallowRef, watch } from "vue";
import { locale, tx, txServer } from "@/i18n";
import {
  listBriefMedia, previewBrief, readBrief, readBriefReceipt, uploadBriefClip, writeBrief,
  type Action, type Brief, type BriefIdentity, type Draft, type Media, type Shot, type Upload, type WriteRequest,
} from "@/api/brief";
import type { Merchant, Order } from "@/api/merchant";

export const seconds = (ms: number) => tx("{0} 秒", [ms / 1000]);
export const mediaName = (item: Media) => item.kind === "image" && locale !== "zh"
  ? item.name.replace(/ · 图 (\d+)$/, (_, n) => " · " + tx("图{0}", [n])) : item.name;
export const statusNames = {
  draft: tx("草稿"), confirmed: tx("脚本已确认"), stale: tx("需要重新核对"), cancelled: tx("已取消确认"),
};
export const actionNames = { save: tx("保存草稿"), confirm: tx("确认脚本"), cancel: tx("取消确认") };
export const modes = { none: tx("无引导"), local_store: tx("到店"), commerce: tx("电商") };
export const voices = { visual: tx("纯画面加屏幕字"), record: tx("后续人工录音"), provided: tx("已许可配音") };
export const shotTypes = { image: tx("自有图片"), clip: tx("实拍片段"), ai: tx("AI 补景计划") };
export const clone = <T>(value: T): T => JSON.parse(JSON.stringify(value));
export const blankShots = () => [3000, 4000, 3400].map((duration_ms): Shot => ({
  duration_ms, source: "", visual: "", grant_id: "", media_id: "", narration: "", caption: "",
  trim_start_ms: 0, trim_end_ms: 0, keep_audio: false, framing: "", shortage: "reject", verified: false,
}));
const unchecked = () => ({ script_checked: false, scope_checked: false, budget_checked: false });

// One request per actor and order. Never persist the customer's draft, voice or video.
type Pending = ({ type: "brief"; body: WriteRequest } | { type: "clip"; body: Upload; file: File }) &
  { sending: boolean; persisted: boolean };
const outbox = shallowReactive(new Map<string, Pending>());
function marker(key: string) {
  try {
    const value = sessionStorage.getItem(key) || "";
    return /^(brief|clip):[a-zA-Z0-9_.-]{8,64}$/.test(value) ? value : "";
  } catch { return ""; }
}
function removeMarker(key: string, value: string) {
  try {
    if (marker(key) === value) sessionStorage.removeItem(key);
  } catch { /* On reload the old ID will be checked again. */ }
}

export function useBrief(shop: Merchant, order: Order) {
  const scope = { workspace_id: shop.workspace_id, actor_id: shop.actor_id };
  const key = "brief.pending:" + JSON.stringify([scope.workspace_id, scope.actor_id, order.id]);
  const pending = computed(() => shop.readonly ? undefined : outbox.get(key));
  const recovery = ref(shop.readonly || pending.value ? "" : marker(key));
  const absent = ref(false);
  const live = shallowRef<Brief>();
  const draft = ref<Draft>();
  const checked = ref(unchecked());
  const view = shallowRef<Brief>();
  const history = shallowRef<Brief>();
  const media = shallowRef<Media[]>([]);
  const error = ref("");
  const notice = ref("");
  const reload = ref(false);
  const task = ref<"read" | "verify" | "preview" | "history" | "">("");
  const busy = computed(() => !!task.value || !!pending.value || !!recovery.value);
  const readonly = computed(() => shop.readonly || live.value?.readonly || reload.value);
  const dirty = computed(() => JSON.stringify(live.value?.draft) !== JSON.stringify(draft.value));
  const confirming = ref(false);
  const cancelling = ref(false);
  const grants = computed(() => (live.value?.scope ?? order.grants).filter(g => g.selected && g.effective.includes("production")));
  const editable = computed(() => !readonly.value && !busy.value && !!draft.value);
  let active = true;
  let ownWrite = false;
  let generation = 0;

  onScopeDispose(() => { active = false; generation++; });
  function invalidate() {
    checked.value = unchecked();
    confirming.value = cancelling.value = false;
    view.value = undefined;
    notice.value = "";
  }
  watch(draft, invalidate, { deep: true, flush: "sync" });
  function sameScope(result: BriefIdentity) {
    return result.workspace_id === scope.workspace_id && result.actor_id === scope.actor_id && result.order_id === order.id;
  }
  function changed() {
    reload.value = true;
    invalidate();
    media.value = [];
    history.value = undefined;
    error.value = tx("门店、工单或许可已变更。请回到工单刷新后重新核对。");
  }
  function valid(result: Brief) {
    if (!sameScope(result) || result.revision !== order.revision || result.profile_revision !== shop.revision) {
      changed();
      return false;
    }
    return true;
  }
  function failed(err: unknown) {
    const response = (err as { response?: { status: number; data?: { detail?: unknown } } }).response;
    const status = response?.status;
    if ([401, 403, 404].includes(status || 0)) {
      live.value = draft.value = undefined;
      changed();
    } else if (status === 409) changed();
    else {
      const detail = response?.data?.detail;
      error.value = typeof detail === "string" ? detail.split("；").map(txServer).join(locale === "zh" ? "；" : "\n") :
        tx("操作未完成，请检查填写内容和网络后重试。");
    }
  }
  function apply(result: Brief) {
    live.value = result;
    const next = clone(result.draft);
    if (!result.readonly && !shop.readonly && next.path === "story") {
      if (next.shots.length < 3) next.shots.push(...blankShots().slice(next.shots.length));
      if (next.voice_mode !== "provided") next.voice_grant_id = "";
      if (next.voice_mode === "visual") for (const shot of next.shots) shot.narration = "";
    }
    if (!result.readonly && !shop.readonly && result.status !== "confirmed" && next.path === "existing") {
      // A pre-existing cut uses the order's product, never hidden story copy.
      next.product = result.facts.product;
      next.moment = next.audience = "";
    }
    if (!result.readonly && !shop.readonly && (result.changed || result.status === "stale")) {
      // Price and date edits require fresh script approval but do not
      // invalidate the shot fidelity checks. Older servers omit the flags.
      if (result.visual_changed !== false || result.scope_changed !== false) {
        for (const shot of next.shots) shot.verified = false;
      }
      next.existing_verified = false;
    }
    draft.value = next;
    history.value = undefined;
    if (result.readonly) media.value = [];
  }
  async function load() {
    if (!active || busy.value) return;
    const seq = ++generation;
    task.value = "read";
    error.value = "";
    try {
      const data = await readBrief(order.id);
      if (generation !== seq || !valid(data)) return;
      const available = !shop.readonly && !data.readonly ? await listBriefMedia(order.id) : undefined;
      if (generation !== seq) return;
      if (available && (!sameScope(available) || available.revision !== order.revision)) return changed();
      media.value = available?.items ?? [];
      apply(data);
    } catch (e) {
      if (seq === generation) failed(e);
    } finally {
      if (seq === generation) task.value = "";
    }
  }

  async function showHistory(version: number) {
    if (!active || busy.value || reload.value) return;
    const seq = ++generation;
    task.value = "history";
    error.value = "";
    history.value = undefined;
    try {
      const data = await readBrief(order.id, version);
      if (generation !== seq) return;
      if (!sameScope(data) || data.version !== version || data.historical !== true) return changed();
      history.value = data;
    } catch (e) {
      if (seq === generation) failed(e);
    } finally {
      if (seq === generation) task.value = "";
    }
  }

  function request(content: Draft) {
    return { ...scope, expected_revision: order.revision, expected_profile_revision: shop.revision,
      expected_version: live.value!.version, draft: clone(content) };
  }

  async function preview() {
    if (!active || !editable.value) return;
    const seq = ++generation;
    const body = request(draft.value!);
    invalidate();
    error.value = "";
    task.value = "preview";
    try {
      const result = await previewBrief(order.id, body);
      if (generation !== seq || JSON.stringify(draft.value) !== JSON.stringify(body.draft)) return;
      if (!valid(result) || result.version !== body.expected_version || !result.preview_hash) return changed();
      if (result.readonly || result.scope_hash !== live.value?.scope_hash) return changed();
      view.value = result;
      return true;
    } catch (e) {
      if (seq === generation) failed(e);
    } finally {
      if (seq === generation) task.value = "";
    }
  }

  function settle(op: Pending) {
    if (pending.value?.body.request_id !== op.body.request_id) return false;
    removeMarker(key, op.type + ":" + op.body.request_id);
    outbox.delete(key);
    return active;
  }

  async function send(op: Pending) {
    if (!active || readonly.value || task.value || pending.value?.sending || recovery.value) return;
    const id = op.body.request_id;
    const replay = !!pending.value;
    if (pending.value && pending.value.body.request_id !== id) return;
    ownWrite = true;
    error.value = notice.value = "";
    try {
      sessionStorage.setItem(key, op.type + ":" + id);
      op.persisted = true;
    } catch { op.persisted = false; }
    outbox.set(key, { ...op, sending: true });
    try {
      if (op.type === "clip") {
        const item = await uploadBriefClip(order.id, op.body, op.file);
        if (item.grant_id !== op.body.grant_id || item.kind !== "clip" || !item.media_id
            || (item.request_id && item.request_id !== id)) throw Error();
        if (!settle(op)) return;
        if (!live.value) {
          await load();
          if (error.value || !active) return;
        }
        invalidate();
        media.value = [...media.value.filter(m => m.grant_id !== item.grant_id), item];
        notice.value = tx("实拍已登记。请在镜头卡中选用并核对裁切。");
      } else {
        const saved = await writeBrief(order.id, op.body);
        if (!sameScope(saved) || saved.receipt?.request_id !== id ||
            saved.receipt.version !== op.body.expected_version + 1 || saved.version < saved.receipt.version) throw Error();
        if (!settle(op) || !valid(saved)) return;
        apply(saved);
        notice.value = replay ? tx("已核实原请求，并读取当前版本。") :
          tx("简报 v{0} · {1}成功", [saved.version, actionNames[op.body.action]]);
      }
      return true;
    } catch (e) {
      const code = (e as { response?: { status?: number } }).response?.status;
      if (code && code < 500 && code !== 408) {
        if (settle(op)) failed(e);
      } else if (pending.value?.body.request_id === id) {
        outbox.set(key, { ...op, sending: false });
      }
    } finally { ownWrite = false; }
  }

  function submit(action: Action) {
    if (!active || !editable.value || !live.value) return;
    const revoke = action === "cancel";
    if (revoke) {
      if (!cancelling.value || live.value.status !== "confirmed" || dirty.value) return;
    } else if (!view.value || (action === "confirm" && (!view.value.can_confirm || !confirming.value ||
        !Object.values(checked.value).every(Boolean)))) return;
    const body: WriteRequest = {
      ...request(revoke ? live.value.draft : draft.value!), request_id: crypto.randomUUID(), action,
      preview_hash: revoke ? "" : view.value!.preview_hash,
      ...(action === "confirm" ? { ...checked.value } : unchecked()),
    };
    return send({ type: "brief", body, sending: false, persisted: false });
  }

  function upload(grant_id: string, file: File) {
    if (!active || !editable.value || !grants.value.some(g => g.kind === "manual" && g.id === grant_id)
        || media.value.some(m => m.grant_id === grant_id)) return;
    return send({ type: "clip", body: { ...scope, grant_id, request_id: crypto.randomUUID(),
      expected_revision: order.revision }, file, sending: false, persisted: false });
  }

  // Full reload discards content. Only reconcile an exact receipt, never guessed matches.
  async function verify() {
    if (!active || !recovery.value || pending.value || task.value) return;
    const token = recovery.value;
    const [type, id] = token.split(":");
    const seq = ++generation;
    error.value = "";
    absent.value = false;
    task.value = "verify";
    try {
      let found = false;
      if (type === "brief") {
        const result = await readBriefReceipt(order.id, id);
        if (seq !== generation) return;
        if (!sameScope(result) || result.request_id !== id || typeof result.found !== "boolean") return changed();
        found = result.found;
      } else if (!shop.readonly) {
        const result = await listBriefMedia(order.id);
        if (seq !== generation) return;
        if (!sameScope(result)) return changed();
        found = result.items.some(m => m.request_id === id);
      }
      absent.value = !found;
      if (found) {
        removeMarker(key, token);
        recovery.value = "";
        task.value = "";
        await load();
        if (active && !error.value) notice.value = tx("已核实原请求，并读取当前版本。");
      }
    } catch (e) {
      if (seq === generation) failed(e);
    } finally {
      if (seq === generation) task.value = "";
    }
  }
  function acknowledge() {
    if (!active || !absent.value || !recovery.value || task.value) return;
    removeMarker(key, recovery.value);
    recovery.value = "";
    return load();
  }
  watch(pending, (current, old) => {
    if (!current && old && !ownWrite) void load();
  }, { flush: "sync" });
  if (recovery.value) void verify();
  else void load();
  return { live, draft, busy, task, view, checked, confirming, cancelling, history, grants, media, notice,
    error, reload, dirty, readonly, pending, recovery, absent, preview, showHistory, submit, upload,
    load, verify, acknowledge, retry: () => pending.value && send(pending.value) };
}
