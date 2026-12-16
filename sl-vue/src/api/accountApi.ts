import client from "./client";
import { authHeaders } from "./webApi";
import type { Account, Me, NewAccount, Usage, UsageCharge, Workspace } from "@/types/account";

const W = "/api/v1/web";

export async function login(username: string, password: string): Promise<{ token: string; me: Me; usage: Usage | null }> {
  return (await client.post(`${W}/auth/login`, { username, password })).data;
}

export async function fetchMe(): Promise<{ me: Me; usage: Usage | null }> {
  return (await client.get(`${W}/auth/me`, { headers: authHeaders() })).data;
}

export async function logout(): Promise<void> {
  await client.post(`${W}/auth/logout`, null, { headers: authHeaders() });
}

export async function changePassword(oldPassword: string, newPassword: string): Promise<void> {
  await client.post(
    `${W}/auth/password`,
    { old_password: oldPassword, new_password: newPassword },
    { headers: authHeaders() },
  );
}

export async function fetchUsage(): Promise<{ usage: Usage; charges: UsageCharge[] }> {
  return (await client.get(`${W}/usage`, { headers: authHeaders() })).data;
}

export async function listWorkspaces(): Promise<{ workspaces: Workspace[]; month: string }> {
  return (await client.get(`${W}/admin/workspaces`, { headers: authHeaders() })).data;
}

export async function createWorkspace(name: string, monthlyBudget: number | null): Promise<Workspace> {
  return (
    await client.post(`${W}/admin/workspaces`, { name, monthly_budget_cny: monthlyBudget }, { headers: authHeaders() })
  ).data;
}

export async function updateWorkspace(
  id: string,
  fields: Partial<Pick<Workspace, "name" | "monthly_budget_cny" | "disabled">>,
): Promise<Workspace> {
  return (await client.patch(`${W}/admin/workspaces/${encodeURIComponent(id)}`, fields, { headers: authHeaders() }))
    .data;
}

export async function workspaceCharges(id: string): Promise<{ usage: Usage; charges: UsageCharge[] }> {
  return (await client.get(`${W}/admin/workspaces/${encodeURIComponent(id)}/charges`, { headers: authHeaders() })).data;
}

export async function listAccounts(): Promise<Account[]> {
  return (await client.get(`${W}/admin/users`, { headers: authHeaders() })).data.users;
}

export async function createAccount(payload: NewAccount): Promise<Account> {
  return (await client.post(`${W}/admin/users`, payload, { headers: authHeaders() })).data;
}

export async function updateAccount(
  id: string,
  fields: Partial<{ display_name: string; password: string; workspace_id: string; is_admin: boolean; disabled: boolean }>,
): Promise<Account> {
  return (await client.patch(`${W}/admin/users/${encodeURIComponent(id)}`, fields, { headers: authHeaders() })).data;
}
