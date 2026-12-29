import client from "./client";
import { authHeaders } from "./token";
import type { OrderVersions, ReviewRound } from "./commercial";
import { randomKey } from "@/review/notes";

export type Post = {
  title: string;
  caption: string;
  topics: string[];
  disclosure: string;
  checklist: string;
  frame_ms: number;
  fit: "crop" | "pad";
  changes: string;
};
export type Packet = {
  digest: string;
  manifest: {
    version: number;
    product: string;
    price: string;
    unit: string;
    conditions: string;
    channel: string;
    start: string;
    end: string;
    timezone: string;
    files: Record<string, string>;
    content: Post;
  };
  approved_at?: string;
  offline?: boolean;
  allowed?: boolean;
  delivered_at?: string;
  withdrawn?: boolean;
  events?: { action: string; at: string; actor?: string; evidence?: string; file?: string }[];
};
export type Preview = Packet & { covers: Record<string, string> };
export type Identity = Pick<OrderVersions, "workspace_id" | "actor_id" | "revision" | "order_id">;
export const url = (s: Identity) => "/api/v1/web/commercial/orders/" + encodeURIComponent(s.order_id);
export function scope(s: Identity, request_id = randomKey()) {
  return { workspace_id: s.workspace_id, actor_id: s.actor_id, expected_revision: s.revision, request_id };
}
export function options(code = "", key = "") {
  return {
    timeout: 90000,
    headers: { ...authHeaders(), ...(code && { "X-Final-Code": code }), ...(key && { "X-Review-Invite": key }) },
  };
}
export async function prepare(s: Identity, version: number, content: Post) {
  return (await client.post<Preview>(url(s) + "/reviews/preview", { version, content }, options())).data;
}
export async function issue(
  s: OrderVersions,
  packet: Packet,
  key: string,
  code: string,
  hours: number,
  id: string,
) {
  const { version, content } = packet.manifest;
  return (
    await client.post<ReviewRound>(
      url(s) + "/reviews",
      {
        ...scope(s, id),
        version,
        reviewer: s.approver,
        hours,
        final: { version, content, digest: packet.digest, replace_id: s.active_review_id || "" },
      },
      options(code, key),
    )
  ).data;
}
export async function decide(
  s: OrderVersions,
  r: ReviewRound,
  action: string,
  evidence: string,
  code: string,
  id: string,
) {
  return (
    await client.post<ReviewRound>(
      url(s) + "/reviews/" + encodeURIComponent(r.id) + "/delivery",
      {
        ...scope(s, id),
        action,
        evidence,
        digest: r.package!.digest,
      },
      options(code),
    )
  ).data;
}
