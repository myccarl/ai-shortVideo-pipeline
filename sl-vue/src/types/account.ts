import type { TakeStep } from "./web";

export interface Me {
  user_id: string | null;
  username: string;
  display_name: string;
  is_admin: boolean;
  merchant_enabled?: boolean;
  ecom_canvas_enabled?: boolean;
  merchant_readonly?: boolean;
  /** signed in with the shared access token (or local access), not an account */
  via_token: boolean;
  workspace: { id: string; name: string };
}

export interface Usage {
  month: string;
  spent_cny: number;
  budget_cny: number | null;
  remaining_cny: number | null;
}

export interface UsageCharge {
  kind: string;
  kind_label: string;
  ref_id: string;
  title: string;
  amount_cny: number;
  status: "reserved" | "settled" | "released" | "unverified";
  created_at: string;
  /** 待核实或已由管理员确认的步骤 */
  receipts?: TakeStep[];
}

export interface Workspace {
  id: string;
  name: string;
  monthly_budget_cny: number | null;
  budget_version: number;
  disabled: boolean;
  is_default: boolean;
  members: number;
  spent_cny?: number;
  created_at: string | null;
}

export interface Account {
  id: string;
  username: string;
  display_name: string;
  workspace_id: string;
  workspace_name: string;
  is_admin: boolean;
  disabled: boolean;
  created_at: string | null;
  last_login_at: string | null;
}

export interface NewAccount {
  username: string;
  password: string;
  workspace_id: string;
  display_name?: string;
  is_admin?: boolean;
}
