import client from "./client";
import { authHeaders } from "./token";

export type Scope = { workspace_id: string; actor_id: string };
export type Source = { kind: "product" | "brand" | "scene" | "prop"; id: string; name: string; digest: string };
export type Profile = {
  name: string; industry: string; audience: string; tone: string;
  cta: "visit" | "none" | "cart"; forbidden: string; brand_id: string; asset_scope: string;
};
export type Merchant = Scope & {
  readonly: boolean; revision: number; profile: Profile; members: { id: string; name: string }[];
  sources: Source[]; source_changed: boolean;
};
export type Fields = {
  assignee_id: string; approver_code: string; contact_ref: string; product: string;
  product_id: string; goal: string; channel: string; seconds: number | null;
  due_date: string; timezone: string; fee_mode: "free" | "paid" | "";
  rounds: number | null; budget_cny: string; request_text: string;
  price_cny: string; promo_start: string; promo_end: string;
};
export type Purpose = "production" | "service" | "review" | "showcase";
export type GrantFields = {
  kind: Source["kind"] | "manual"; source_id: string; source_digest: string;
  owner: string; evidence_ref: string; expires_on: string;
  production: boolean; services: string[]; reviewers: string[]; showcase: boolean;
};
export type Grant = GrantFields & {
  selected: boolean; removable: boolean;
  id: string; name: string; revoked: Purpose[]; effective: Purpose[]; blocked_reason: string;
  withdrawals: { reason: string; at: string; actor_id: string; purposes: Purpose[];
    affected_reviews: string[]; pending_files: string[] }[];
};
export type Status = "materials" | "production" | "feedback" | "delivery" | "editing" | "final" | "delivered";
export type Order = Scope & {
  id: string; revision: number; status: Status; fields: Fields; profile: Profile;
  profile_revision: number; profile_changed: boolean; source_changed: boolean;
  missing: string[]; grants: Grant[];
  history: { actor_id: string; event: string; at: string; revision: number }[];
};
export type Dashboard = Scope & { counts: Partial<Record<Status, number>>; orders: Order[] };

export type Change =
  | { profile: Profile; source_digest?: string }
  | { fields: Fields; orderId?: string; source_digest?: string }
  | { grant: GrantFields; orderId: string }
  | { detach: true; grantId: string; orderId: string }
  | { reason: string; purposes: Purpose[]; grantId: string; orderId: string };
export type Write = Scope & { request_id: string; expected_revision: number } & Change;
type Receipt = { request_id: string; order_id: string; revision: number };
type Saved = (Order | Merchant) & { receipt?: Receipt };

const merchant = "/api/v1/web/merchant";
const orders = "/api/v1/web/commercial/orders";
const url = (id: string) => `${orders}/${encodeURIComponent(id)}`;
const options = () => ({ headers: authHeaders() });

export async function readMerchant() {
  return (await client.get<Merchant>(merchant, options())).data;
}
export async function readReceipt(requestId: string) {
  return (await client.get<Scope & Receipt & { found: boolean }>(merchant + "/requests/" + encodeURIComponent(requestId), options())).data;
}
export async function listOrders() {
  return (await client.get<Dashboard>(orders, options())).data;
}
export async function readOrder(id: string) {
  return (await client.get<Order>(url(id), options())).data;
}
export async function writeMerchant(change: Write): Promise<Saved> {
  if ("profile" in change) return (await client.patch<Merchant>(merchant, change, options())).data;
  if ("fields" in change) {
    const { orderId, ...body } = change;
    return orderId
      ? (await client.patch<Order>(url(orderId), body, options())).data
      : (await client.post<Order>(orders, body, options())).data;
  }
  if ("grant" in change) {
    const { orderId, ...body } = change;
    return (await client.post<Order>(url(orderId) + "/grants", body, options())).data;
  }
  const endpoint = url(change.orderId) + "/grants/" + encodeURIComponent(change.grantId);
  const { workspace_id, actor_id, request_id, expected_revision } = change;
  const body = { workspace_id, actor_id, request_id, expected_revision };
  if ("detach" in change) return (await client.post<Order>(endpoint + "/detach", body, options())).data;
  return (await client.post<Order>(endpoint + "/revoke", {
    ...body, purposes: change.purposes, reason: change.reason,
  }, options())).data;
}
