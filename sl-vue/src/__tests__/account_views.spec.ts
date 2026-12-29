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
import AdminView from "@/views/AdminView.vue";
import LoginView from "@/views/LoginView.vue";
import { useAuthStore } from "@/stores/auth";
import type { Me } from "@/types/account";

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
