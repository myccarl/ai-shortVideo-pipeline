import client from "./client";
import { authHeaders } from "./webApi";
import type { Account, Me, NewAccount, Usage, UsageCharge, Workspace } from "@/types/account";
import type { ChargeResult } from "@/types/web";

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
  fields: Partial<Pick<Workspace, "name" | "disabled">> &
    (Pick<Workspace, "monthly_budget_cny" | "budget_version"> | { monthly_budget_cny?: never; budget_version?: never }),
): Promise<Workspace> {
  return (await client.patch(`${W}/admin/workspaces/${encodeURIComponent(id)}`, fields, { headers: authHeaders() }))
    .data;
}

export async function workspaceCharges(id: string): Promise<{ usage: Usage; charges: UsageCharge[] }> {
  return (await client.get(`${W}/admin/workspaces/${encodeURIComponent(id)}/charges`, { headers: authHeaders() })).data;
}

export async function confirmCharge(
  workspace: string, batch: string, receipt: string, result: ChargeResult,
): Promise<{ usage: Usage; charges: UsageCharge[] }> {
  const url = `${W}/admin/workspaces/${encodeURIComponent(workspace)}/charges/${encodeURIComponent(batch)}/confirm`;
  return (await client.post(url, { receipt_id: receipt, result }, { headers: authHeaders() })).data;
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

export interface SelectionRow {
  project_id: string; index: number; stage: "video" | "frame"; kind: string; source: string;
  round_id: string; presentation_id: string; category: string; model: string; rule_version: string;
  created_at: string; blind: boolean; recommended: number | null; chosen: number | null;
  exclusion: string | null; elapsed_ms: number | null; cost_cny: number; measured_cny: number;
  batch_id: string; input_hash: string; order: number[]; eligible: number[]; ranking: number[];
  pairs: number[][]; simulated: boolean; visible: boolean; top: number | null;
}

interface Rate {
  samples: number; hits: number; rate: number | null;
}

export interface SelectionReport {
  workspace_id: string; total: number; page: number; size: number;
  dimensions: Record<"category" | "model" | "rule_version", string[]>;
  samples: number; covered: number; hits: number;
  coverage: number | null; agreement: number | null; override: number | null;
  visible: Rate; blind: Rate; first_pass: Rate;
  median_ms: number | null; p90_ms: number | null; cost_per_adoption_cny: number | null;
  measured_share: number | null; exclusions: Record<string, number>; details: SelectionRow[];
}

export async function selectionReport(workspace: string, params: Record<string, string | number | boolean>) {
  return (await client.get<SelectionReport>(`${W}/admin/workspaces/${encodeURIComponent(workspace)}/selection-report`,
    { params, headers: authHeaders() })).data;
}

export async function selectionEvents(workspace: string, row: SelectionRow, page: number) {
  const url = `${W}/admin/workspaces/${encodeURIComponent(workspace)}/selection-events/${row.project_id}/${row.round_id}`;
  return (await client.get<{ events: SelectionRow[]; more: boolean }>(url, { params: { page }, headers: authHeaders() })).data;
}
