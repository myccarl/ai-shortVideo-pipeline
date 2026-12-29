import { enableAutoUnmount, flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Me } from "@/types/account";
import type { Grant, Merchant, Order, Scope } from "@/api/merchant";
import { setupLocale } from "@/i18n";
import { useAuthStore } from "@/stores/auth";
import MerchantView from "@/views/MerchantView.vue";

const { get, post, patch } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), patch: vi.fn() }));
vi.mock("@/api/client", () => ({ default: { get, post, patch } }));
enableAutoUnmount(afterEach);

const base = "/api/v1/web";
const orders = base + "/commercial/orders";
const me = (workspace = "store", user = "staff"): Me => ({
  user_id: user, workspace: { id: workspace, name: "同名门店" }, merchant_enabled: true,
  is_admin: false, via_token: false, username: user, display_name: user,
});
const actor: Scope = { workspace_id: "store", actor_id: "staff" };
function merchant(scope = actor): Merchant {
  return {
    ...scope, readonly: false, revision: 2,
    profile: { name: "桂花小店", industry: "咖啡", audience: "", cta: "none", brand_id: "", tone: "", forbidden: "", asset_scope: "" },
    members: [{ id: scope.actor_id, name: "经办人一" }, { id: "second", name: "经办人二" }],
    sources: [{ kind: "product", name: "冰拿铁", id: "P01", digest: "a".repeat(64) }], source_changed: false,
  };
}
function sample(scope = actor): Order {
  return {
    ...scope, id: "O1", status: "materials", revision: 3, profile_revision: 1, profile_changed: true,
    profile: { ...merchant(scope).profile, name: "旧店名" }, source_changed: false, missing: ["交付日", "素材制作许可"],
    fields: {
      assignee_id: scope.actor_id, approver_code: "", contact_ref: "", product: scope.workspace_id + "-单品",
      product_id: "", goal: "", channel: "", seconds: null, rounds: 0, due_date: "", timezone: "Asia/Shanghai",
      fee_mode: "", budget_cny: "0.00", request_text: "", price_cny: "", promo_start: "", promo_end: "",
    },
    history: [{ actor_id: scope.actor_id, at: "2026-12-01", event: "新建工单", revision: 3 }], grants: [],
  };
}
const dashboard = (o: Order) => ({
  workspace_id: o.workspace_id, actor_id: o.actor_id, orders: [o],
  counts: { materials: 1, production: 0, feedback: 0, delivery: 0 },
});
const grant: Grant = {
  id: "G1", selected: true, removable: true, name: "原片", kind: "manual", source_id: "IMG-1", source_digest: "", evidence_ref: "E-1",
  owner: "店方", expires_on: "2099-12-01", production: true, services: ["A"], reviewers: [], showcase: false,
  revoked: [], effective: ["production", "service"], blocked_reason: "", withdrawals: [],
};
const historical = (): Grant => ({
  ...grant, selected: false, removable: false, effective: [], blocked_reason: "已移出本次制作",
});
let shop: Merchant, order: Order;
function later<T>() {
  let finish!: (v: T) => void;
  const response = new Promise<T>((resolve) => { finish = resolve; });
  return { finish, response };
}
beforeEach(() => {
  vi.resetAllMocks();
  setActivePinia(createPinia());
  useAuthStore().me = me();
  shop = merchant();
  order = sample();
  get.mockImplementation(async (url: string) => ({ data: url === base + "/merchant" ? shop : url === orders ? dashboard(order) : order }));
  patch.mockImplementation(async (url: string) => ({ data: url === base + "/merchant" ? shop : order }));
  post.mockImplementation(async () => ({ data: order }));
});

const open = async () => {
  const w = mount(MerchantView);
  await flushPromises();
  return w;
};
const detail = async () => {
  const w = await open();
  await w.get("[data-testid=order-item]").trigger("click");
  await flushPromises();
  return w;
};

describe("Merchant workspace", () => {
  it("hides the page and makes no request for disabled or shared access", async () => {
    useAuthStore().me = { ...me(), merchant_enabled: false };
    const w = await open();
    expect(w.text()).toBe("");
    useAuthStore().me = { ...me(), via_token: true, user_id: null };
    await flushPromises();
    expect(get).not.toHaveBeenCalled();
  });

  it("A01 ignores a late order list after an account switch even for identical names", async () => {
    const slow = later<unknown>();
    get.mockResolvedValueOnce({ data: shop }).mockReturnValueOnce(slow.response);
    const w = await open();
    const other = { ...actor, workspace_id: "neighbor" };
    shop = merchant(other);
    order = sample(other);
    useAuthStore().me = me("neighbor");
    await flushPromises();
    expect(w.text()).toContain("neighbor-单品");
    slow.finish({ data: dashboard(sample()) });
    await flushPromises();
    expect(w.text()).not.toContain("store-单品");
    expect(w.text()).toContain("neighbor-单品");
  });

  it("A01 discards mixed-scope payloads even without a Pinia transition", async () => {
    order.actor_id = "other";
    const w = await open();
    expect(w.text()).toContain("账号或工作区已变化");
    expect(w.text()).not.toContain("store-单品");
    expect(w.find("[data-testid=order-new]").exists()).toBe(false);
  });

  it("A01 late order creation cannot open a different operator’s detail or restore the old form", async () => {
    const slow = later<unknown>();
    post.mockReturnValueOnce(slow.response);
    const w = await open();
    await w.get("[data-testid=order-new]").trigger("click");
    await w.get("[name=product]").setValue("原经办人草稿");
    await w.get("form").trigger("submit");
    shop = merchant({ ...actor, actor_id: "second" });
    order = sample(shop);
    useAuthStore().me = me("store", "second");
    await flushPromises();
    slow.finish({ data: sample() });
    await flushPromises();
    expect(w.find("[data-testid=order-detail]").exists()).toBe(false);
    await w.get("[data-testid=order-new]").trigger("click");
    expect((w.get("[name=product]").element as HTMLInputElement).value).toBe("");
    expect((w.get("[name=assignee_id]").element as HTMLSelectElement).value).toBe("second");
  });

  it("A02 pins the library digest and keeps each permission off by default", async () => {
    const w = await detail();
    await w.get("[data-testid=grant-new]").trigger("click");
    await w.get("[name=kind]").setValue("product");
    await w.get("[name=source_id]").setValue("P01");
    await w.get("[name=owner]").setValue("店家");
    await w.get("[name=evidence_ref]").setValue("AUTH-01");
    await w.get("[name=expires_on]").setValue("2099-01-01");
    await w.get("[name=production]").setValue(true);
    await w.get("form").trigger("submit");
    await flushPromises();
    expect(post).toHaveBeenCalledWith(orders + "/O1/grants", expect.objectContaining({
      ...actor, expected_revision: 3,
      grant: expect.objectContaining({ production: true, reviewers: [], showcase: false, services: [],
        source_id: "P01", source_digest: "a".repeat(64) }),
    }), expect.anything());
  });

  it("A02 read-only mode allows targeted revocation and displays affected records", async () => {
    useAuthStore().me = { ...me(), merchant_enabled: false, merchant_readonly: true };
    shop.readonly = true;
    order.grants = [grant];
    const w = await detail();
    expect(w.find("[data-testid=grant-new]").exists()).toBe(false);
    expect(w.find("[data-testid=order-edit]").exists()).toBe(false);
    await w.get("[data-testid=grant-revoke]").trigger("click");
    await w.get("[name=withdraw-service]").setValue(true);
    await w.get("[name=reason]").setValue("停止转交");
    order = { ...order, revision: 4, grants: [{ ...grant, revoked: ["service"], effective: ["production"], withdrawals: [
      { reason: "停止转交", actor_id: "staff", at: "2026-12-12", purposes: ["service"], affected_reviews: [], pending_files: ["IMG-1"] },
    ] }] };
    await w.get("form").trigger("submit");
    await flushPromises();
    expect(post).toHaveBeenCalledWith(orders + "/O1/grants/G1/revoke", expect.objectContaining({
      purposes: ["service"], expected_revision: 3, reason: "停止转交",
    }), expect.anything());
    expect(w.text()).toContain("待处理文件 IMG-1");
    expect(w.find("[data-testid=revoke-save]").exists()).toBe(false);
  });

  it("A02 allows revoking unrevoked original scopes even if the source is blocked", async () => {
    order.grants = [{ ...grant, effective: [], revoked: ["service"], blocked_reason: "已过保留期限" }];
    const w = await detail();
    expect(w.text()).toContain("已过保留期限");
    await w.get("[data-testid=grant-revoke]").trigger("click");
    expect(w.find("[name=withdraw-service]").exists()).toBe(false);
    await w.get("[name=withdraw-production]").setValue(true);
    await w.get("[name=reason]").setValue("到期后撤回");
    await w.get("form").trigger("submit");
    await flushPromises();
    expect(post.mock.calls[0][1].purposes).toEqual(["production"]);
  });

  it("A02 confirms removal without revoking rights and keeps the history visible", async () => {
    order.grants = [grant];
    const w = await detail();
    expect(w.get("[data-testid=grant-selected]").text()).toContain("本次选用");
    await w.get("[data-testid=grant-detach]").trigger("click");
    expect(w.text()).toContain("原许可不会撤回");
    expect(w.text()).toContain("重新登记");
    expect(w.find("[data-testid=grant-revoke]").exists()).toBe(false);
    await w.get("[data-testid=detach-cancel]").trigger("click");
    expect(post).not.toHaveBeenCalled();
    await w.get("[data-testid=grant-detach]").trigger("click");
    order = { ...order, revision: 4, grants: [historical()] };
    const button = w.get("[data-testid=detach-confirm]");
    await Promise.all([button.trigger("click"), button.trigger("click")]);
    await flushPromises();
    expect(post).toHaveBeenCalledTimes(1);
    expect(post).toHaveBeenCalledWith(orders + "/O1/grants/G1/detach", {
      ...actor, request_id: expect.any(String), expected_revision: 3,
    }, expect.anything());
    expect(w.get("[data-testid=grant-history]").text()).toContain("历史");
    expect(w.text()).toContain("已移出本次制作");
    expect(w.find("[data-testid=grant-detach]").exists()).toBe(false);
    expect(w.find("[data-testid=grant-revoke]").exists()).toBe(true);
    expect(w.text()).not.toContain("有效许可 · 内部制作");
  });

  it("A02 never detaches required or historical sources, even with unused permissions", async () => {
    order.grants = [
      { ...grant, kind: "product", removable: false },
      { ...historical(), id: "G2", removable: true },
    ];
    const w = await detail();
    expect(w.find("[data-testid=grant-detach]").exists()).toBe(false);
    expect(w.findAll("[data-testid=grant-revoke]")).toHaveLength(2);
  });

  it("A02 read-only operators may revoke historical rights but cannot change selection", async () => {
    useAuthStore().me = { ...me(), merchant_enabled: false, merchant_readonly: true };
    shop.readonly = true;
    order.grants = [historical(), { ...grant, id: "G2" }];
    const w = await detail();
    expect(w.find("[data-testid=grant-detach]").exists()).toBe(false);
    const old = w.findAll("[data-testid=grant-record]").find(g => g.find("[data-testid=grant-history]").exists())!;
    await old.get("[data-testid=grant-revoke]").trigger("click");
    await old.get("[name=withdraw-production]").setValue(true);
    await old.get("[name=reason]").setValue("原件撤回");
    await old.get("form").trigger("submit");
    await flushPromises();
    expect(post).toHaveBeenCalledWith(orders + "/O1/grants/G1/revoke", expect.objectContaining({
      expected_revision: 3, purposes: ["production"], reason: "原件撤回",
    }), expect.anything());
  });

  it("A02 warns before changing or clearing a product, not when keeping its ID", async () => {
    order.fields.product_id = "P01";
    shop.sources.push({ ...shop.sources[0]!, id: "P02", name: "热拿铁" });
    const w = await detail();
    await w.get("[data-testid=order-edit]").trigger("click");
    const warn = () => w.find("[data-testid=product-change-warning]");
    expect(warn().exists()).toBe(false);
    await w.get("[name=product_id]").setValue("P02");
    expect(warn().text()).toContain("原商品");
    await w.get("[name=product_id]").setValue("");
    expect(warn().text()).toContain("重新登记");
    await w.get("[name=product_id]").setValue("P01");
    expect(warn().exists()).toBe(false);
    expect(patch).not.toHaveBeenCalled();
  });

  it("localizes the studio assignee and publishing channel but preserves order text", async () => {
    await setupLocale("ru");
    try {
      shop.members[0].name = "本地制作";
      order.fields.channel = "抖音";
      order.fields.request_text = "请保留抖音原片";
      const w = await detail();
      expect(w.text()).toContain("Локальная студия");
      expect(w.text()).not.toContain("本地制作");
      expect(w.text()).toContain("Douyin");
      expect(w.text()).toContain(order.fields.request_text);
      await w.get("[data-testid=order-edit]").trigger("click");
      expect(w.get("[name=assignee_id]").text()).toContain("Локальная студия");
      expect(w.get<HTMLInputElement>("[name=channel]").element.value).toBe("抖音");
    } finally {
      await setupLocale("zh");
    }
  });

  it("A02 translates the selection, removal prompt, history and switch warning", async () => {
    await setupLocale("en");
    try {
      order.fields.product_id = "P01";
      order.grants = [
        { ...grant, effective: [], blocked_reason: "权属、授权凭证或期限待补" },
        { ...historical(), id: "G2" },
      ];
      for (const event of ["登记素材许可 G2", "移出本次制作 G2", "撤回素材许可 G2"]) {
        order.history.push({ ...order.history[0]!, event });
      }
      const w = await detail();
      expect(w.get("[data-testid=order-missing]").text()).toContain("Production permission");
      expect(w.text()).toContain("Missing rights holder, evidence or retention date");
      expect(w.text()).toContain("Permissions recorded for G2");
      expect(w.text()).toContain("Permissions revoked for G2");
      expect(w.text()).toContain("Removed from this production");
      expect(w.text()).toContain("Removed from this production G2");
      expect(w.get("[data-testid=grant-detach]").text()).toBe("Remove from this production");
      await w.get("[data-testid=grant-detach]").trigger("click");
      expect(w.text()).toContain("Register it again");
      await w.get("[data-testid=detach-cancel]").trigger("click");
      await w.get("[data-testid=order-edit]").trigger("click");
      await w.get("[name=product_id]").setValue("");
      expect(w.get("[data-testid=product-change-warning]").text()).toContain("previous product");
    } finally {
      await setupLocale("zh");
    }
  });

  it("A03 retries removal once with the same request and displays the latest order", async () => {
    order.grants = [grant];
    post.mockRejectedValueOnce(new Error("timeout"));
    const w = await detail();
    await w.get("[data-testid=grant-detach]").trigger("click");
    await w.get("[data-testid=detach-confirm]").trigger("click");
    await flushPromises();
    const request = post.mock.calls[0][1];
    order = { ...order, revision: 5, grants: [historical()], fields: { ...order.fields, product: "最新版" } };
    post.mockResolvedValueOnce({ data: {
      ...order, receipt: { request_id: request.request_id, order_id: order.id, revision: 4 },
    } });
    await w.get("[data-testid=merchant-retry]").trigger("click");
    await flushPromises();
    expect(post.mock.calls[1][1]).toEqual(request);
    expect(w.text()).toContain("已读取最新记录");
    expect(w.text()).toContain("最新版");
    expect(w.text()).toContain("v5");
    expect(w.find("[data-testid=grant-detach]").exists()).toBe(false);
    expect(w.find("[data-testid=merchant-pending]").exists()).toBe(false);
  });

  it("A03 re-reads after a replay instead of displaying an earlier authorization", async () => {
    order.grants = [grant];
    const w = await detail();
    await w.get("[data-testid=order-edit]").trigger("click");
    patch.mockRejectedValueOnce(new Error("timeout"));
    await w.get("form").trigger("submit");
    await flushPromises();
    const request = patch.mock.calls[0][1];
    patch.mockResolvedValueOnce({ data: {
      ...order, revision: 5, status: "production", missing: [],
      receipt: { request_id: request.request_id, order_id: order.id, revision: 4 },
    } });
    order = { ...order, revision: 6, grants: [{ ...grant, effective: [], revoked: ["production", "service"] }] };
    await w.get("[data-testid=merchant-retry]").trigger("click");
    await flushPromises();
    expect(w.text()).toContain("已读取最新记录");
    expect(w.text()).toContain("待补料");
    expect(w.text()).toContain("v6");
    expect(w.text()).not.toContain("有效许可 · 内部制作");
  });

  it("A02 can remove a manual record awaiting documentation", async () => {
    order.grants = [{ ...grant, owner: "", evidence_ref: "", production: false, services: [], effective: [] }];
    const w = await detail();
    expect(w.find("[data-testid=grant-revoke]").exists()).toBe(false);
    await w.get("[data-testid=grant-detach]").trigger("click");
    await w.get("[data-testid=detach-confirm]").trigger("click");
    await flushPromises();
    expect(post.mock.calls[0][0]).toBe(orders + "/O1/grants/G1/detach");
  });

  it.each(["request_id", "order_id"])("A03 retains a pending write on a mismatched receipt %s", async field => {
    const w = await detail();
    await w.get("[data-testid=order-edit]").trigger("click");
    patch.mockImplementationOnce(async (_, body) => ({ data: {
      ...order, revision: 5, receipt: { request_id: body.request_id, order_id: order.id, revision: 4, [field]: "unrelated" },
    } }));
    await w.get("form").trigger("submit");
    await flushPromises();
    expect(w.find("[data-testid=merchant-pending]").exists()).toBe(true);
    expect(w.text()).not.toContain("保存成功");
    await w.get("[data-testid=merchant-retry]").trigger("click");
    await flushPromises();
    expect(patch.mock.calls[1][1]).toEqual(patch.mock.calls[0][1]);
    expect(w.find("[data-testid=merchant-pending]").exists()).toBe(false);
  });

  it.each(["brand", "product"])("A03 requires explicit consent to update the same %s ID", async kind => {
    shop.sources = [{ kind: kind as "brand" | "product", id: "P01", digest: "c".repeat(64), name: "新版" }];
    shop.source_changed = order.source_changed = true;
    shop.profile.brand_id = order.fields.product_id = "P01";
    const w = await open();
    for (const rebind of [false, true]) {
      if (kind === "product") {
        if (!w.find("[data-testid=order-detail]").exists()) {
          await w.get("[data-testid=order-item]").trigger("click");
          await flushPromises();
        }
        await w.get("[data-testid=order-edit]").trigger("click");
      } else await w.get("[data-testid=profile-open]").trigger("click");
      if (rebind) await w.get("[name=rebind]").setValue(true);
      await w.get("form").trigger("submit");
      await flushPromises();
      expect(patch.mock.calls.at(-1)![1].source_digest).toBe(rebind ? "c".repeat(64) : undefined);
    }
  });

  it("A03 double-clicks and a timeout reuse one immutable request across unmount", async () => {
    post.mockRejectedValueOnce(new Error("request timed out"));
    const w = await open();
    await w.get("[data-testid=order-new]").trigger("click");
    await w.get("[name=product]").setValue("桂花拿铁");
    await w.get("[name=product_id]").setValue("P01");
    await w.get("[name=budget_cny]").setValue("12.30");
    const form = w.get("form");
    await Promise.all([form.trigger("submit"), form.trigger("submit")]);
    await flushPromises();
    expect(post).toHaveBeenCalledTimes(1);
    const payload = post.mock.calls[0][1];
    expect(payload).toMatchObject({ ...actor, expected_revision: 2, fields: { budget_cny: "12.30", product: "桂花拿铁" }, source_digest: "a".repeat(64) });
    expect(payload.request_id).toBeTruthy();
    w.unmount();
    const reopened = await open();
    expect(reopened.find("[data-testid=merchant-pending]").exists()).toBe(true);
    await reopened.get("[data-testid=merchant-retry]").trigger("click");
    await flushPromises();
    expect(post.mock.calls[1][1]).toEqual(payload);
    expect(reopened.text()).toContain("旧店名");
    expect(reopened.text()).toContain("门店资料已更新");
    expect(reopened.find("[data-testid=merchant-pending]").exists()).toBe(false);
  });

  it("A03 sends revision zero for first profile and no order until the profile exists", async () => {
    shop.revision = 0;
    const w = await open();
    expect(w.find("[data-testid=order-new]").exists()).toBe(false);
    await w.get("[name=name]").setValue("桂花咖啡");
    await w.get("form").trigger("submit");
    await flushPromises();
    expect(patch).toHaveBeenCalledWith(base + "/merchant", expect.objectContaining({
      ...actor, expected_revision: 0, profile: expect.objectContaining({ name: "桂花咖啡", cta: "none" }),
    }), expect.anything());
  });

  it.each(["approver_code", "contact_ref"])("A04 blocks phone numbers in %s", async field => {
    const w = await detail();
    await w.get("[data-testid=order-edit]").trigger("click");
    await w.get("[name=" + field + "]").setValue("13800000000");
    await w.get("form").trigger("submit");
    expect(w.text()).toContain("勿填手机号");
    expect(patch).not.toHaveBeenCalled();
  });

  it("A04 shows missing facts and preserves explicit zero values during reassignment", async () => {
    const w = await detail();
    expect(w.get("[data-testid=order-missing]").text()).toContain("交付日");
    await w.get("[data-testid=order-edit]").trigger("click");
    await w.get("[name=assignee_id]").setValue("second");
    await w.get("form").trigger("submit");
    await flushPromises();
    expect(patch).toHaveBeenCalledWith(orders + "/O1", expect.objectContaining({
      ...actor, expected_revision: 3, fields: expect.objectContaining({ assignee_id: "second", rounds: 0, budget_cny: "0.00", seconds: null }),
    }), expect.anything());
  });

  it("A04 refreshes on conflict, does not silently rebase or retry a stale edit", async () => {
    const w = await detail();
    await w.get("[data-testid=order-edit]").trigger("click");
    patch.mockRejectedValueOnce({ response: { status: 409 } });
    order = { ...sample(), revision: 4, fields: { ...order.fields, product: "新版" } };
    await w.get("form").trigger("submit");
    await flushPromises();
    expect(w.text()).toContain("新版");
    expect(w.text()).toContain("请求冲突");
    expect(w.find("[data-testid=merchant-pending]").exists()).toBe(false);
    expect(patch).toHaveBeenCalledTimes(1);
  });
});

describe("Recovering a merchant request after reload", () => {
  const key = 'merchant.pending:["store","staff"]';
  const id = "pending-7a";
  const receipt = { ...actor, request_id: id, found: true, order_id: "O1", revision: 1 };

  beforeEach(() => sessionStorage.clear());
  afterEach(() => {
    vi.unstubAllGlobals();
    sessionStorage.clear();
  });

  it("writes only the scoped ID before sending and clears it after success", async () => {
    const w = await open();
    await w.get("[data-testid=order-new]").trigger("click");
    await w.get("[name=request_text]").setValue("Do not persist");
    const slow = later<unknown>();
    post.mockReturnValueOnce(slow.response);
    await w.get("form").trigger("submit");
    expect(sessionStorage.length).toBe(1);
    expect(sessionStorage.getItem(key)).toEqual(post.mock.calls[0][1].request_id);
    slow.finish({ data: order });
    await flushPromises();
    expect(sessionStorage.getItem(key)).toBeNull();
  });

  it("opens the exact saved order, not the first row, and never resends on reload", async () => {
    sessionStorage.setItem(key, id);
    get.mockResolvedValueOnce({ data: receipt }).mockResolvedValueOnce({ data: shop })
      .mockResolvedValueOnce({ data: { ...dashboard(order), orders: [{ ...order, id: "O2" }, order] } });
    const w = await open();
    expect(get.mock.calls[0][0]).toBe(base + "/merchant/requests/" + id);
    expect(w.get("[data-testid=order-detail]").text()).toContain("O1");
    expect(w.text()).toContain("原请求保存成功");
    expect(sessionStorage.getItem(key)).toBeNull();
    expect(post).not.toHaveBeenCalled();
    expect(patch).not.toHaveBeenCalled();
  });

  it("retains a marker on failures and mismatched IDs until a matching receipt is found", async () => {
    sessionStorage.setItem(key, id);
    get.mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce({ data: { ...receipt, request_id: "wrong-id" } })
      .mockResolvedValueOnce({ data: { ...receipt, actor_id: "other" } })
      .mockResolvedValueOnce({ data: { ...receipt, order_id: "" } });
    const w = await open();
    for (let i = 0; i < 3; i++) {
      expect(w.find("[data-testid=merchant-ack]").exists()).toBe(false);
      expect(sessionStorage.getItem(key)).toBe(id);
      await w.get("[data-testid=merchant-verify]").trigger("click");
      await flushPromises();
    }
    expect(w.find("[data-testid=merchant-recovery]").exists()).toBe(false);
    expect(w.find("[data-testid=order-list]").exists()).toBe(true);
    expect(sessionStorage.getItem(key)).toBeNull();
  });

  it("requires explicit acknowledgment after the server reports no match and a fresh dashboard loads", async () => {
    sessionStorage.setItem(key, id);
    get.mockResolvedValueOnce({ data: { ...receipt, found: false, order_id: "", revision: 0 } });
    const w = await open();
    expect(w.get("[data-testid=order-new]").attributes("disabled")).toBeDefined();
    expect(sessionStorage.getItem(key)).toBe(id);
    await w.get("[data-testid=merchant-ack]").trigger("click");
    expect(w.get("[data-testid=order-new]").attributes("disabled")).toBeUndefined();
    expect(sessionStorage.getItem(key)).toBeNull();
    expect(post).not.toHaveBeenCalled();
  });

  it("ignores a slow receipt after identity change and keeps the original operator’s marker", async () => {
    sessionStorage.setItem(key, id);
    const slow = later<unknown>();
    get.mockReturnValueOnce(slow.response);
    const w = await open();
    shop = merchant({ ...actor, actor_id: "other" });
    order = sample(shop);
    useAuthStore().me = me("store", "other");
    await flushPromises();
    slow.finish({ data: receipt });
    await flushPromises();
    expect(sessionStorage.getItem(key)).toBe(id);
    expect(w.find("[data-testid=merchant-recovery]").exists()).toBe(false);
    expect(w.find("[data-testid=order-detail]").exists()).toBe(false);
    expect(get.mock.calls.filter(([url]) => url.includes("/requests/"))).toHaveLength(1);
  });

  it("retries the same immutable body after SPA remount when session storage is blocked", async () => {
    const unavailable = () => { throw new Error("blocked"); };
    vi.stubGlobal("sessionStorage", { setItem: unavailable, getItem: unavailable, removeItem: unavailable });
    const w = await open();
    post.mockRejectedValueOnce(new Error("timeout"));
    await w.get("[data-testid=order-new]").trigger("click");
    await w.get("form").trigger("submit");
    await flushPromises();
    w.unmount();
    const reopened = await open();
    expect(reopened.text()).toContain("会话存储不可用");
    await reopened.get("[data-testid=merchant-retry]").trigger("click");
    await flushPromises();
    expect(post.mock.calls[1][1]).toEqual(post.mock.calls[0][1]);
    expect(reopened.find("[data-testid=merchant-pending]").exists()).toBe(false);
  });
});
