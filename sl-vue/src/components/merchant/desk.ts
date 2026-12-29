import { computed, onScopeDispose, ref, shallowReactive, watch } from "vue";
import { tx, txServer } from "@/i18n";
import {
  listOrders, readMerchant, readOrder, readReceipt, writeMerchant,
  type Change, type Dashboard, type Merchant, type Order, type Purpose, type Scope, type Status, type Write,
} from "@/api/merchant";

export const statuses: Record<Status, string> = {
  materials: tx("待补料"), production: tx("待制作"), feedback: tx("待反馈"), delivery: tx("待交付"),
  editing: tx("改稿中"), final: tx("待终审"), delivered: tx("已交付"),
};
export const purposes: Record<Purpose, string> = {
  production: tx("内部制作"), service: tx("指定外部服务"), review: tx("客户审看"), showcase: tx("公开案例"),
};
export const sourceNames = {
  manual: tx("手工登记"), product: tx("商品"), brand: tx("品牌包"), scene: tx("店景"), prop: tx("道具"),
};
export const memberName = (name: string) => name === "本地制作" ? txServer(name) : name;
export const ctaNames = { none: tx("无引导"), visit: tx("到店"), cart: tx("购物车") };

// One unresolved request per operator and workspace. Keep the exact request in
// memory across navigation, never copy the brief or permissions to web storage.
const outbox = shallowReactive(new Map<string, { request: Write; sending: boolean; persisted: boolean }>());
const markerKey = (key: string) => "merchant.pending:" + key;

function readMarker(key: string) {
  try {
    const id = sessionStorage.getItem(markerKey(key)) ?? "";
    return /^[A-Za-z0-9_.-]{8,64}$/.test(id) ? id : "";
  } catch { return ""; }
}

function remember(key: string, id: string) {
  try {
    sessionStorage.setItem(markerKey(key), id);
    return true;
  } catch { return false; }
}

function forget(key: string, id: string) {
  try {
    if (readMarker(key) === id) sessionStorage.removeItem(markerKey(key));
  } catch { /* The next page load can safely verify the marker again. */ }
}
const message = (err: unknown) => {
  const d = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  return typeof d === "string" ? txServer(d) : tx("操作未完成，请核对填写内容后重试。");
};

export type Page = "list" | "profile" | "new" | "edit" | "detail" | "grant" | "brief";
export function useMerchantDesk(scope: Scope, openOrder?: string) {
  const key = JSON.stringify([scope.workspace_id, scope.actor_id]);
  const pending = computed(() => outbox.get(key));
  const recovery = ref(pending.value ? "" : readMarker(key));
  const verifiedAbsent = ref(false);
  const shop = ref<Merchant>();
  const dashboard = ref<Dashboard>();
  const selected = ref<Order>();
  const page = ref<Page>("list");
  const loading = ref(false);
  const error = ref("");
  const notice = ref("");
  const busy = computed(() => loading.value || !!pending.value || !!recovery.value);
  let active = true;
  let seq = 0;
  let ownWrite = false;

  onScopeDispose(() => { active = false; seq++; });

  function matches(data: Scope) {
    return data.actor_id === scope.actor_id && data.workspace_id === scope.workspace_id;
  }

  function clearDesk() {
    shop.value = dashboard.value = selected.value = undefined;
    notice.value = "";
    page.value = "list";
    error.value = tx("账号或工作区已变化，请刷新登录状态。");
  }

  async function refresh(id?: string) {
    const gen = ++seq;
    error.value = "";
    loading.value = true;
    try {
      const [merchant, list, order] = await Promise.all([readMerchant(), listOrders(), id ? readOrder(id) : undefined]);
      if (seq !== gen) return;
      if (!matches(merchant) || !matches(list) || !list.orders.every(matches) ||
          (order && (!matches(order) || order.id !== id))) return clearDesk();
      shop.value = merchant;
      dashboard.value = list;
      selected.value = order;
      page.value = order ? "detail" : merchant.revision || merchant.readonly ? "list" : "profile";
      return true;
    } catch (err) {
      if (seq !== gen) return;
      clearDesk();
      error.value = message(err);
    } finally {
      if (seq === gen) loading.value = false;
    }
  }

  // On a full reload we know only the original request ID. Never reconstruct
  // an unknown body or release the form on a network error or partial match.
  async function verify() {
    const id = recovery.value;
    if (!active || !id || loading.value || pending.value) return;
    const gen = ++seq;
    verifiedAbsent.value = false;
    error.value = "";
    loading.value = true;
    try {
      const receipt = await readReceipt(id);
      if (seq !== gen) return;
      if (!matches(receipt) || receipt.request_id !== id) return clearDesk();
      if (receipt.found === false) {
        verifiedAbsent.value = !!(await refresh());
      } else if (receipt.found === true && receipt.revision > 0 && typeof receipt.order_id === "string") {
        if (await refresh(receipt.order_id || undefined)) {
          notice.value = tx("已核实原请求保存成功，已读取最新记录。");
          forget(key, id);
          recovery.value = "";
        }
      } else {
        error.value = tx("无法核对原请求，请重试。");
      }
    } catch (err) {
      if (seq === gen) error.value = tx("无法核对原请求，请重试。");
    } finally {
      if (seq === gen) loading.value = false;
    }
  }
  function acknowledge() {
    if (!active || loading.value || !verifiedAbsent.value || !recovery.value) return;
    forget(key, recovery.value);
    recovery.value = "";
    verifiedAbsent.value = false;
  }

  async function send(request: Write) {
    if (!active || pending.value?.sending || loading.value) return;
    ownWrite = true;
    const persisted = remember(key, request.request_id);
    outbox.set(key, { request, sending: true, persisted });
    error.value = notice.value = "";
    try {
      const result = await writeMerchant(request);
      const orderId = "id" in result ? result.id : "";
      const { receipt } = result;
      if (!matches(result) || ("orderId" in request && request.orderId && request.orderId !== orderId) ||
          (receipt && (receipt.request_id !== request.request_id || receipt.order_id !== orderId))) {
        outbox.set(key, { request, sending: false, persisted });
        if (active) clearDesk();
        return;
      }
      forget(key, request.request_id);
      outbox.delete(key);
      if (!active) return;
      // A receipt identifies an earlier write. Re-read the live order, including permissions.
      if (await refresh(orderId || undefined)) {
        if (receipt) notice.value = tx("已核实原请求保存成功，已读取最新记录。");
        else if ("detach" in request) notice.value = tx("已移出本次制作，原许可和历史记录已保留。");
        else notice.value = "purposes" in request ? tx("撤回已记录，相关用途已停止。") : tx("保存成功");
      }
    } catch (err) {
      const code = (err as { response?: { status?: number } })?.response?.status;
      if (!code || code >= 500 || code === 408) {
        outbox.set(key, { request, sending: false, persisted });
      } else {
        forget(key, request.request_id);
        outbox.delete(key);
        if (!active) return;
        if (code === 409) {
          await refresh("orderId" in request ? request.orderId : undefined);
          error.value ||= tx("资料已变化或请求冲突。已重新读取，请核对后修改。");
        } else if ([401, 403, 404].includes(code)) clearDesk();
        else error.value = message(err);
      }
    } finally {
      ownWrite = false;
    }
  }

  function save(change: Change) {
    if (!active || busy.value || !shop.value || (shop.value.readonly && !("purposes" in change))) return;
    const orderId = "orderId" in change && change.orderId;
    if (orderId && selected.value?.id !== orderId) return;
    const expected_revision = orderId ? selected.value!.revision : shop.value.revision;
    return send(JSON.parse(JSON.stringify({ ...scope, request_id: crypto.randomUUID(), expected_revision, ...change })));
  }

  // A write from a previous mount can finish while this one is reading.
  watch(pending, (current, previous) => {
    if (!current && previous && !ownWrite) void refresh();
  }, { flush: "sync" });

  if (recovery.value) void verify();
  else void refresh(openOrder || undefined);
  return { recovery, verifiedAbsent, verify, acknowledge, shop, dashboard, selected, page, loading, pending, busy, error, notice, refresh, save,
    retry: () => pending.value && send(pending.value.request) };
}
