import { computed, onScopeDispose, ref, shallowReactive, shallowRef, watch } from "vue";
import { useRouter } from "vue-router";
import { getCanvasReceipt, importSource, inspectSource, listVersions,
  type Check, type ImportInput, type OrderVersions, type Version } from "@/api/commercial";
import { readOrder, type Order } from "@/api/merchant";
import { tx } from "@/i18n";
import { canvasRoute, problem, sameUser } from "./labels";

// Across the job and order views the only durable state is the receipt IDs.
// A dropped or rejected body cannot be recovered from browser storage.
type Attempt = {
  id: string; hash: string; input: ImportInput; parent: number | null;
  parentIdentity: string; permissions: string;
};
type Pending = {
  id: string; attempt?: Attempt; parked: string[]; busy: boolean;
  observers: number; memoryOnly?: boolean; completed?: { origin: symbol };
};
const queue = new Map<string, Pending>();
function marker(key: string) {
  try { return sessionStorage.getItem(key) || ""; } catch { return ""; }
}
const receipts = (key: string) => marker(key).split(",").filter(Boolean);

function productionGrants(order: Order) {
  return JSON.stringify(order.grants.filter(g => g.selected && g.effective.includes("production"))
    .map(g => [g.id, g.kind, g.source_id, g.source_digest, g.evidence_ref, g.expires_on])
    .sort(([a], [b]) => a.localeCompare(b)));
}
function parentIdentity(v?: Version) {
  return JSON.stringify(v && [v.version, v.project_id, v.brief_version, v.fingerprint, v.available] || []);
}
export function validateVersions(data: OrderVersions, order: Order) {
  if (!sameUser(data, order) || data.order_id !== order.id ||
      data.versions.some(v => v.order_id !== order.id || !sameUser(v, order) ||
        !Number.isInteger(v.version) || v.version < 1)) throw Error();
  return data;
}
export function useTransfer(order: Order, refresh: () => void) {
  const router = useRouter();
  const origin = Symbol();
  const key = JSON.stringify(["commercial", order.workspace_id, order.actor_id, order.id]);
  const parkedKey = key + ":receipts";
  const pending = queue.get(key) ?? shallowReactive<Pending>({
    id: marker(key), parked: receipts(parkedKey), observers: 0, busy: false,
  });
  queue.set(key, pending);
  pending.observers++;
  const parked = computed(() => pending.parked);
  const attempt = computed(() => pending.attempt);
  const requestId = computed(() => pending.id);
  const submitting = computed(() => pending.busy);
  const checking = ref(false);
  const absent = ref(false);
  const error = ref("");
  const preview = shallowRef<Check>();
  const accepted = ref(false);
  let current: ImportInput | undefined;
  let serial = 0;
  let live = true;
  function retire() {
    // With storage unavailable, keep the IDs in memory across navigation.
    if (!pending.observers && !pending.busy && !pending.attempt &&
        (!pending.memoryOnly || (!pending.parked.length && !pending.id))) queue.delete(key);
  }
  onScopeDispose(() => {
    live = false;
    serial++;
    pending.observers--;
    retire();
  });

  function reset() {
    serial++;
    checking.value = false;
    current = preview.value = undefined;
    accepted.value = false;
    error.value = "";
    absent.value = false;
  }
  watch(requestId, id => { if (id) reset(); }, { flush: "sync" });
  watch(() => pending.completed, event => { if (event?.origin !== origin) refresh(); });

  function release(id: string, keep = false) {
    if (id !== pending.id) return;
    const ids = new Set([...pending.parked, ...receipts(parkedKey)]);
    ids.delete(id);
    pending.parked = keep ? [id, ...ids] : [...ids];
    try {
      sessionStorage.setItem(parkedKey, pending.parked.join(","));
      if (marker(key) === id) sessionStorage.removeItem(key);
      pending.memoryOnly = false;
    } catch { pending.memoryOnly = true; }
    pending.attempt = undefined;
    pending.id = "";
    reset();
  }
  function complete(id: string, projectId: string) {
    release(id);
    pending.completed = { origin };
    if (live) void router.push(canvasRoute(projectId));
  }
  async function inspect(input: ImportInput) {
    if (submitting.value || requestId.value) return;
    reset();
    const seq = serial;
    checking.value = true;
    try {
      const data = await inspectSource(order.id, input);
      if (seq !== serial || requestId.value) return;
      if (data.order_id !== order.id || data.brief_version !== input.fields.brief_version ||
          !data.preview_hash || Number(data.incremental_cny) !== 0 ||
          (input.file ? data.variant !== "upload" :
            data.job_id !== input.fields.job_id || data.variant !== input.fields.variant)) throw Error();
      if (data.parent_version !== null && (!Number.isInteger(data.parent_version) || data.parent_version < 1)) throw Error();
      // Uploads pin their parent in the signed request itself. A replay of
      // an existing version may have another parent and can only be opened.
      if (input.file && !data.existing_project_id) {
        if (data.parent_version && data.parent_version !== input.fields.parent_version) throw Error();
        data.parent_version = input.fields.parent_version || null;
      }
      current = input;
      preview.value = data;
      return data;
    } catch (e) { if (seq === serial) error.value = problem(e).message; }
    finally { if (seq === serial) checking.value = false; }
  }

  // A missing receipt is inconclusive. Never retransmit an MP4 to discover
  // that the current principal, grant, brief or latest parent has changed.
  async function revalidate(item: Attempt) {
    try {
      const [fresh, data] = await Promise.all([readOrder(order.id), listVersions(order.id)]);
      const versions = validateVersions(data, order).versions;
      const latest = [...versions].sort((a,b) => b.version - a.version)[0];
      const fields = item.input.fields;
      if (!sameUser(fresh, order) || fresh.id !== order.id || fresh.revision !== fields.expected_revision ||
          data.revision !== fields.expected_revision || data.brief_status !== "confirmed" ||
          data.brief_version !== fields.brief_version || productionGrants(fresh) !== item.permissions ||
          fresh.missing?.length || fresh.source_changed || parentIdentity(latest) !== item.parentIdentity ||
          (latest?.version ?? null) !== item.parent) throw Error();
      return live && pending.attempt === item;
    } catch {
      if (pending.attempt === item) {
        pending.attempt = undefined;
        error.value = tx("无法确认工单、制作授权、简报或父版本仍与上次一致。已停止重发，请用原请求号核对结果。");
      }
      return false;
    }
  }
  async function send(item: Attempt, retrying = false) {
    if (pending.busy || pending.attempt !== item) return;
    error.value = "";
    pending.busy = true;
    try {
      if (retrying && !await revalidate(item)) return;
      const data = await importSource(order.id, item.input, { preview_hash: item.hash, request_id: item.id });
      if (!sameUser(data, order) || data.order_id !== order.id || data.request_id !== item.id || !data.available || !data.project_id) throw Error();
      if (pending.attempt === item) complete(item.id, data.project_id);
    } catch (e) {
      const { status, message } = problem(e);
      if (pending.attempt !== item) return;
      if (status && status >= 400 && status < 500 && status !== 408) {
        // A retry's rejection (including login expiry) says nothing about
        // whether the earlier, unanswered request committed.
        release(item.id, retrying || status === 409 || status === 404 || status === 401);
      }
      error.value = message;
    } finally {
      pending.busy = false;
      retire();
    }
  }
  function confirm(parent?: Version) {
    if (submitting.value || requestId.value || checking.value || !accepted.value ||
        !current || !preview.value || preview.value.existing_project_id ||
        (parent?.version ?? null) !== preview.value.parent_version) return;
    const item = { id: crypto.randomUUID(), hash: preview.value.preview_hash, input: current,
      parent: preview.value.parent_version, parentIdentity: parentIdentity(parent), permissions: productionGrants(order) };
    pending.attempt = item;
    pending.id = item.id;
    try { sessionStorage.setItem(key, item.id); } catch { pending.memoryOnly = true; }
    return send(item);
  }
  async function verify() {
    const id = requestId.value;
    if (!id || pending.busy) return;
    pending.busy = true;
    absent.value = false;
    error.value = "";
    try {
      const data = await getCanvasReceipt(order.id, id);
      if (id !== requestId.value) return;
      if (!sameUser(data, order) || data.order_id !== order.id || data.request_id !== id) throw Error();
      if (data.found && data.project_id) complete(id, data.project_id);
      else if (data.found === false) {
        absent.value = true;
        if (pending.attempt) await revalidate(pending.attempt);
      } else throw Error();
    } catch (e) {
      if (id !== requestId.value) return;
      pending.attempt = undefined;
      error.value = problem(e).message;
    } finally {
      pending.busy = false;
      retire();
    }
  }
  function dismiss() {
    if (!submitting.value && requestId.value) release(requestId.value, true);
  }
  function recall(id: string) {
    if (requestId.value || checking.value || !parked.value.includes(id)) return;
    pending.id = id;
    return verify();
  }
  return { requestId, attempt, checking, submitting, absent, error, preview, accepted, parked,
    reset, inspect, confirm, verify, dismiss, recall, retry: () => attempt.value && send(attempt.value, true) };
}
