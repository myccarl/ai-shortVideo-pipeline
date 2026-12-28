import { computed, onScopeDispose, ref, shallowReactive, shallowRef } from "vue";
import { useRouter } from "vue-router";
import { getCanvasReceipt, importSource, inspectSource, type Check, type ImportInput } from "@/api/commercial";
import type { Order } from "@/api/merchant";
import { tx } from "@/i18n";
import { canvasRoute, problem, sameUser } from "./labels";

// File bytes and form fields stay in memory. A reload needs only the receipt ID.
type Attempt = { id: string; hash: string; input: ImportInput };
const queue = shallowReactive(new Map<string, Attempt>());
function marker(key: string) {
  try { return sessionStorage.getItem(key) || ""; } catch { return ""; }
}

export function useTransfer(order: Order) {
  const router = useRouter();
  const key = JSON.stringify(["commercial", order.workspace_id, order.actor_id, order.id]);
  const attempt = computed(() => queue.get(key));
  const recovery = ref(marker(key));
  const requestId = computed(() => attempt.value?.id || recovery.value);
  const checking = ref(false);
  const submitting = ref(false);
  const absent = ref(false);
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
  }
  function forget(id: string) {
    if (queue.get(key)?.id === id) queue.delete(key);
    if (recovery.value === id) recovery.value = "";
    try { if (marker(key) === id) sessionStorage.removeItem(key); } catch { /* unavailable */ }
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
      current = input;
      preview.value = data;
    } catch (e) { if (seq === serial) error.value = problem(e).message; }
    finally { if (seq === serial) checking.value = false; }
  }

  async function send(item: Attempt) {
    if (submitting.value || attempt.value !== item) return;
    error.value = "";
    submitting.value = true;
    try {
      const data = await importSource(order.id, item.input, { preview_hash: item.hash, request_id: item.id });
      if (!sameUser(data, order) || data.order_id !== order.id || data.request_id !== item.id || !data.available || !data.project_id) throw Error();
      if (attempt.value !== item) return;
      forget(item.id);
      reset();
      if (live) void router.push(canvasRoute(data.project_id));
    } catch (e) {
      const { status, message } = problem(e);
      if (attempt.value !== item) return;
      if (status && status >= 400 && status < 500 && status !== 408) {
        forget(item.id);
        reset();
      }
      error.value = message;
    } finally { submitting.value = false; }
  }
  function confirm() {
    if (submitting.value || requestId.value || checking.value || !accepted.value ||
        !current || !preview.value || preview.value.existing_project_id) return;
    const item = { id: crypto.randomUUID(), hash: preview.value.preview_hash, input: current };
    queue.set(key, item);
    try { sessionStorage.setItem(key, item.id); } catch { /* use the in-memory queue */ }
    return send(item);
  }
  async function verify() {
    const id = requestId.value;
    if (!id || submitting.value) return;
    submitting.value = true;
    absent.value = false;
    error.value = "";
    try {
      const data = await getCanvasReceipt(order.id, id);
      if (!live || id !== requestId.value) return;
      if (!sameUser(data, order) || data.order_id !== order.id || data.request_id !== id) throw Error();
      if (data.found && data.project_id) {
        forget(id);
        reset();
        void router.push(canvasRoute(data.project_id));
      } else if (!data.found) absent.value = true;
    } catch (e) { error.value = problem(e).message; }
    finally { submitting.value = false; }
  }
  function dismiss() {
    if (!submitting.value && absent.value && !attempt.value) {
      forget(requestId.value);
      absent.value = false;
      reset();
    }
  }
  return { requestId, attempt, checking, submitting, absent, error, preview, accepted,
    reset, inspect, confirm, verify, dismiss, retry: () => attempt.value && send(attempt.value) };
}
