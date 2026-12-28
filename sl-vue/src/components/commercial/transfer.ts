import { computed, onScopeDispose, ref, shallowReactive, shallowRef } from "vue";
import { useRouter } from "vue-router";
import { getCanvasReceipt, importSource, inspectSource, type Check, type ImportInput } from "@/api/commercial";
import type { Order } from "@/api/merchant";
import { tx } from "@/i18n";
import { canvasRoute, problem, sameUser } from "./labels";

// Files and form fields never leave memory for recovery. Only receipt IDs
// survive reloads. An unresolved receipt can be parked without replaying it.
type Attempt = { id: string; hash: string; input: ImportInput; parent: number | null };
const queue = shallowReactive(new Map<string, Attempt>());
const sending = shallowReactive(new Set<string>());
function marker(key: string) {
  try { return sessionStorage.getItem(key) || ""; } catch { return ""; }
}

export function useTransfer(order: Order) {
  const router = useRouter();
  const key = JSON.stringify(["commercial", order.workspace_id, order.actor_id, order.id]);
  const parkedKey = key + ":receipts";
  const parked = ref(marker(parkedKey).split(",").filter(Boolean));
  const attempt = computed(() => queue.get(key));
  const recovery = ref(attempt.value ? "" : marker(key));
  const requestId = computed(() => attempt.value?.id || recovery.value);
  const checking = ref(false);
  const verifying = ref(false);
  const submitting = computed(() => verifying.value || sending.has(requestId.value));
  const absent = ref(false);
  const blocked = ref(false);
  const error = ref("");
  const preview = shallowRef<Check>();
  const accepted = ref(false);
  let current: ImportInput | undefined;
  let serial = 0;
  let live = true;
  onScopeDispose(() => { live = false; serial++; });

  function reset() {
    serial++;
    checking.value = false;
    current = preview.value = undefined;
    accepted.value = false;
    error.value = "";
    absent.value = blocked.value = false;
  }
  function remember(id: string, keep: boolean) {
    parked.value = parked.value.filter(old => old !== id);
    if (keep) parked.value.unshift(id);
    try { sessionStorage.setItem(parkedKey, parked.value.join(",")); } catch { /* memory only */ }
  }
  function release(id: string, keep = false) {
    if (queue.get(key)?.id === id) queue.delete(key);
    if (recovery.value === id) recovery.value = "";
    try { if (marker(key) === id) sessionStorage.removeItem(key); } catch { /* unavailable */ }
    remember(id, keep);
    reset();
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

  async function send(item: Attempt) {
    if (submitting.value || blocked.value || attempt.value !== item) return;
    error.value = "";
    sending.add(item.id);
    try {
      const data = await importSource(order.id, item.input, { preview_hash: item.hash, request_id: item.id });
      if (!sameUser(data, order) || data.order_id !== order.id || data.request_id !== item.id || !data.available || !data.project_id) throw Error();
      if (attempt.value !== item) return;
      release(item.id);
      if (live) void router.push(canvasRoute(data.project_id));
    } catch (e) {
      const { status, message } = problem(e);
      if (attempt.value !== item) return;
      if (status && status >= 400 && status < 500 && status !== 408) {
        // A conflict can also be reported after a concurrent import. Keep
        // the ID for explicit verification, but never resend a rejected file.
        release(item.id, status === 409 || status === 404);
      }
      error.value = message;
    } finally { sending.delete(item.id); }
  }
  function confirm() {
    if (submitting.value || requestId.value || checking.value || !accepted.value ||
        !current || !preview.value || preview.value.existing_project_id) return;
    const item = { id: crypto.randomUUID(), hash: preview.value.preview_hash, input: current,
      parent: preview.value.parent_version };
    queue.set(key, item);
    reset();
    try { sessionStorage.setItem(key, item.id); } catch { /* use the in-memory queue */ }
    return send(item);
  }
  async function verify() {
    const id = requestId.value;
    if (!id || submitting.value) return;
    verifying.value = true;
    absent.value = false;
    error.value = "";
    try {
      const data = await getCanvasReceipt(order.id, id);
      if (!live || id !== requestId.value) return;
      if (!sameUser(data, order) || data.order_id !== order.id || data.request_id !== id) throw Error();
      if (data.found && data.project_id) {
        release(id);
        void router.push(canvasRoute(data.project_id));
      } else if (data.found === false) absent.value = true;
      else throw Error();
    } catch (e) {
      if (!live || id !== requestId.value) return;
      const { status, message } = problem(e);
      if (status === 404 || status === 409 || status === 403) {
        // Do not retain a retryable body when the grant or bundle cannot be verified.
        recovery.value = id;
        queue.delete(key);
        blocked.value = true;
      }
      error.value = message;
    } finally { verifying.value = false; }
  }
  function dismiss() {
    if (!submitting.value && requestId.value) release(requestId.value, true);
  }
  function recall(id: string) {
    if (requestId.value || checking.value || !parked.value.includes(id)) return;
    reset();
    recovery.value = id;
    return verify();
  }
  return { requestId, attempt, checking, submitting, absent, error, preview, accepted, parked,
    reset, inspect, confirm, verify, dismiss, recall, retry: () => attempt.value && send(attempt.value) };
}
