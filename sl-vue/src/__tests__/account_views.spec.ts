import { setupLocale } from "@/i18n";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

const replace = vi.fn();
vi.mock("vue-router", () => ({
  useRoute: () => ({ query: { redirect: "/ecom" } }),
  useRouter: () => ({ replace, push: vi.fn() }),
}));

vi.mock("@/api/accountApi", () => ({
  login: vi.fn(),
  fetchMe: vi.fn(),
  logout: vi.fn(),
  changePassword: vi.fn(),
  fetchUsage: vi.fn(),
  listWorkspaces: vi.fn(),
  createWorkspace: vi.fn(),
  updateWorkspace: vi.fn(),
  workspaceCharges: vi.fn(),
  confirmCharge: vi.fn(),
  listAccounts: vi.fn(),
  createAccount: vi.fn(),
  updateAccount: vi.fn(),
}));

vi.mock("@/api/webApi", () => ({
  setWebToken: vi.fn(),
  extractApiError: vi.fn((err: unknown, fallback = "error") => {
    const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
    return detail ?? fallback;
  }),
}));

import * as api from "@/api/accountApi";
import * as web from "@/api/webApi";
import UsageCharges from "@/components/UsageCharges.vue";
import AdminView from "@/views/AdminView.vue";
import LoginView from "@/views/LoginView.vue";
import { useAuthStore } from "@/stores/auth";
import type { Me, Usage, UsageCharge, Workspace } from "@/types/account";
import type { ChargeResult, TakeStep } from "@/types/web";

const me = (over: Partial<Me> = {}): Me => ({
  user_id: "u_1",
  username: "alice",
  display_name: "小李",
  is_admin: false,
  via_token: false,
  workspace: { id: "w_1", name: "满杯奶茶" },
  ...over,
});

beforeEach(() => {
  setActivePinia(createPinia());
  vi.clearAllMocks();
});

describe("LoginView", () => {
  it("signs in, keeps the session token and returns to the page asked for", async () => {
    vi.mocked(api.login).mockResolvedValue({ token: "ws1_abc", me: me(), usage: null });
    const w = mount(LoginView);
    await w.get("[data-testid=login-username]").setValue(" alice ");
    await w.get("[data-testid=login-password]").setValue("secret-pass-1");
    await w.get("form").trigger("submit");
    await flushPromises();
    expect(api.login).toHaveBeenCalledWith("alice", "secret-pass-1");
    expect(web.setWebToken).toHaveBeenCalledWith("ws1_abc");
    expect(useAuthStore().me?.workspace.name).toBe("满杯奶茶");
    expect(replace).toHaveBeenCalledWith("/ecom");
  });

  it("shows the server's reason when sign-in fails", async () => {
    vi.mocked(api.login).mockRejectedValue({ response: { status: 401, data: { detail: "账号或密码不对" } } });
    const w = mount(LoginView);
    await w.get("[data-testid=login-username]").setValue("alice");
    await w.get("[data-testid=login-password]").setValue("nope");
    await w.get("form").trigger("submit");
    await flushPromises();
    expect(w.get("[data-testid=login-error]").text()).toBe("账号或密码不对");
    expect(replace).not.toHaveBeenCalled();
  });
});

describe("AdminView", () => {
  it("lists customers with usage, saves a limit and opens an account", async () => {
    useAuthStore().me = me({ is_admin: true, via_token: true, user_id: null });
    vi.mocked(api.listWorkspaces).mockResolvedValue({
      month: "2026-12",
      workspaces: [
        { id: "default", name: "默认工作区", monthly_budget_cny: null, budget_version: 0, disabled: false, is_default: true, members: 0, spent_cny: 0, created_at: null },
        { id: "w_1", name: "满杯奶茶", monthly_budget_cny: 100, budget_version: 0, disabled: false, is_default: false, members: 1, spent_cny: 12.5, created_at: null },
      ],
    });
    vi.mocked(api.listAccounts).mockResolvedValue([]);
    vi.mocked(api.updateWorkspace).mockResolvedValue({ monthly_budget_cny: null, budget_version: 1 } as never);
    vi.mocked(api.createAccount).mockResolvedValue({} as never);

    const w = mount(AdminView);
    await flushPromises();
    expect(w.get("[data-testid=admin-workspaces]").text()).toContain("¥12.50");

    await w.get("[data-testid=budget-w_1]").setValue("");
    await w.get("[data-testid=budget-w_1]").trigger("keyup.enter");
    await flushPromises();
    expect(api.updateWorkspace).toHaveBeenCalledWith("w_1", { monthly_budget_cny: null, budget_version: 0 });

    expect((w.get("[data-testid=user-workspace]").element as HTMLSelectElement).value).toBe("w_1");
    await w.get("[data-testid=user-username]").setValue("bob");
    await w.get("[data-testid=user-password]").setValue("secret-pass-2");
    await w.findAll("form")[1]!.trigger("submit");
    await flushPromises();
    expect(api.createAccount).toHaveBeenCalledWith(
      expect.objectContaining({ username: "bob", password: "secret-pass-2", workspace_id: "w_1", is_admin: false }),
    );
    expect(w.get("[data-testid=admin-notice]").text()).toContain("账号已开通");
  });
});

it("localizes login and administration without changing customer names", async ({ onTestFinished }) => {
  onTestFinished(() => setupLocale("zh"));
  await setupLocale("ru");
  const login = mount(LoginView);
  await login.findAll("button").find(button => button.text().includes("администратора"))!.trigger("click");
  expect(login.get("[data-testid=login-token]").attributes("placeholder")).toBe("Токен доступа");
  expect(login.text()).not.toMatch(/\p{Script=Han}/u);
  login.unmount();

  useAuthStore().me = me({ is_admin: true });
  vi.mocked(api.listWorkspaces).mockResolvedValue({ month: "2026-12", workspaces: [
    { id: "default", name: "默认工作区", monthly_budget_cny: null, budget_version: 0, disabled: false, is_default: true, members: 1, created_at: null },
  ] });
  vi.mocked(api.listAccounts).mockResolvedValue([{
    id: "1", username: "user", display_name: "李明", is_admin: false, workspace_id: "default", workspace_name: "默认工作区",
    disabled: false, last_login_at: null, created_at: null,
  }]);
  const admin = mount(AdminView);
  await flushPromises();
  expect(admin.text()).toContain("Личная студия");
  expect(admin.text()).toContain("李明");
  expect(admin.text()).not.toContain("默认工作区");
  expect(admin.findAll("button").map(b => b.text()).join(" ")).not.toMatch(/\p{Script=Han}|[a-z]{3,}/u);
  admin.unmount();
});

describe("unverified charges", () => {
  const usage: Usage = { month: "2026-12", spent_cny: 3, budget_cny: null, remaining_cny: null };
  const charge = (result?: ChargeResult): UsageCharge => {
    const step: TakeStep = { id: "b-1-0-video", slot: 1, retry: 0, kind: "video", state: "unknown", amount_cny: result === "refunded" ? 0 : 3,
      actual_cny: null, task_id: "job-1", billed_by: "kling3/kling-3.0" };
    if (result) step.confirmed = { result, amount_cny: 3, at: "2026-12-29T02:30:00+00:00", by: "boss" };
    return { kind: "clip_regen", kind_label: "重拍", ref_id: "b", title: "随行杯", amount_cny: step.amount_cny,
      status: result === "refunded" ? "released" : result ? "settled" : "unverified", created_at: "2026-12-28T08:00:00+00:00", receipts: [step] };
  };
  const steps = (w: { findAll: (s: string) => { text: () => string }[] }) => w.findAll("[data-testid=charge-step]").map((s) => s.text());
  const spending = (spent: number) => ({ month: "2026-12", workspaces: [["w_1", "满杯奶茶", spent], ["w_2", "半日咖啡", 7]].map(([id, name, spent_cny]) => ({
    id, name, spent_cny, monthly_budget_cny: null, budget_version: 0, disabled: false, is_default: false, members: 1, created_at: null }) as Workspace) });

  async function details() {
    useAuthStore().me = me({ is_admin: true });
    vi.mocked(api.listWorkspaces).mockResolvedValue(spending(3));
    vi.mocked(api.listAccounts).mockResolvedValue([]);
    vi.mocked(api.workspaceCharges).mockResolvedValue({ usage, charges: [charge()] });
    const w = mount(AdminView);
    await flushPromises();
    await w.findAll("button").find((b) => b.text() === "¥3.00")!.trigger("click");
    await flushPromises();
    return w;
  }
  const press = async (w: Awaited<ReturnType<typeof details>>, label: string) => {
    await w.findAll("button").find((b) => b.text() === label)!.trigger("click");
    await flushPromises();
  };

  it.each([["确认已扣费", "charged", "已扣费 ¥3.00", "已结算"], ["确认已退款", "refunded", "已退款 ¥3.00", "已释放"]] as const)(
    "%s: asks first, then shows who answered and when", async (label, result, shown, notice) => {
      const ask = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValue(true);
      vi.mocked(api.confirmCharge).mockResolvedValue({ usage, charges: [charge(result)] });
      const w = await details();
      expect(steps(w)[0]).toContain("待核实 ¥3.00 · 供应商 kling3/kling-3.0 · 任务号 job-1");
      await press(w, label);
      expect(api.confirmCharge).not.toHaveBeenCalled();
      await press(w, label);
      expect(ask.mock.calls[1]![0]).toMatch(/视频 · 待核实 ¥3\.00 .*任务号 job-1\n\n供应商.*¥3\.00/);
      expect(api.confirmCharge).toHaveBeenCalledWith("w_1", "b", "b-1-0-video", result);
      expect(steps(w)[0]).toContain(`${shown} · 供应商 kling3/kling-3.0 · 任务号 job-1`);
      expect(steps(w)[0]).toContain("确认于 2026-12-29 02:30 boss");
      expect(w.text()).not.toContain("确认已");
      expect(w.get("[data-testid=admin-notice]").text()).toContain(notice);
    });

  it("shows the other administrator's answer when that one came first", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const w = await details();
    vi.mocked(api.confirmCharge).mockRejectedValue({ response: { status: 409, data: { detail: "这笔费用不在待核实状态，请刷新" } } });
    vi.mocked(api.workspaceCharges).mockResolvedValue({ usage, charges: [charge("refunded")] });
    vi.mocked(api.listWorkspaces).mockResolvedValue(spending(0));
    await press(w, "确认已扣费");
    expect(w.text()).toContain("不在待核实状态");
    expect(steps(w)[0]).toContain("已退款 ¥3.00");
    expect(w.findAll("button").map((b) => b.text())).toContain("¥0.00"); // 本月已用
  });

  it("does not show one customer's charges under another", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const w = await details();
    let answer!: (data: { usage: Usage; charges: UsageCharge[] }) => void;
    vi.mocked(api.confirmCharge).mockReturnValue(new Promise((resolve) => { answer = resolve; }));
    await press(w, "确认已退款");
    vi.mocked(api.workspaceCharges).mockResolvedValue({ usage, charges: [{ ...charge("charged"), title: "拿铁" }] });
    await press(w, "¥7.00"); // 结果还没回来，先点开了另一个客户
    answer({ usage, charges: [charge("refunded")] });
    await flushPromises();
    expect(w.text()).toContain("拿铁");
    expect(w.text()).not.toContain("随行杯");
  });

  it("shows a bill above the quote until it is answered", () => {
    const over = (c: UsageCharge) => {
      Object.assign(c.receipts![0]!, { state: "returned", actual_cny: 5, overrun: true });
      return steps(mount(UsageCharges, { props: { charges: [c], confirmable: true } }))[0];
    };
    expect(over(charge())).toContain("实测 ¥3.00 · 供应商返回 ¥5 · 供应商 kling3/kling-3.0 · 任务号 job-1");
    expect(over(charge("refunded"))).toContain("已退款 ¥3.00 · 供应商 kling3/kling-3.0 · 任务号 job-1");
  });

  it("leaves the answer to administrators", () => {
    const w = mount(UsageCharges, { props: { charges: [charge()] } });
    expect(steps(w)[0]).toContain("任务号 job-1");
    expect(w.findAll("button")).toHaveLength(0);
  });
});
