import type { Scope, Fields, Grant } from "./merchant";
import client from "./client";
import { authHeaders } from "./token";

export type Shot = {
  visual: string; source: "image" | "clip" | "ai" | ""; grant_id: string; media_id: string;
  narration: string; caption: string; duration_ms: number;
  trim_start_ms: number; trim_end_ms: number; keep_audio: boolean;
  framing: "" | "fit" | "crop"; shortage: "reject" | "freeze"; verified: boolean;
};
export type Draft = {
  path: "story" | "existing"; product: string; audience: string; moment: string;
  mode: "local_store" | "commerce" | "none"; cta: string;
  voice_mode: "visual" | "record" | "provided" | ""; voice_grant_id: string;
  opinions: string; claims: { text: string; evidence: string; grant_id: string }[];
  price_type: "regular" | "promo" | ""; unit: string; conditions: string;
  price_card: boolean; card_ms: number; transition_ms: number; tail_ms: number;
  shots: Shot[]; existing_ref: string; existing_grant_id: string;
  existing_duration_ms: number; existing_verified: boolean;
};
export type Action = "save" | "confirm" | "cancel";
export type Entry = { version: number; action: Action; actor_id: string; at: string };
export type BriefIdentity = Scope & { order_id: string };
export type Brief = BriefIdentity & {
  revision: number; profile_revision: number; store_name: string; readonly: boolean;
  version: number; facts: Fields; scope: Grant[]; draft: Draft; history: Entry[]; status: "draft" | "confirmed" | "stale" | "cancelled";
  changed?: boolean; visual_changed?: boolean; scope_changed?: boolean; facts_changed?: boolean; unverified?: boolean;
  missing: string[]; warnings: string[]; timeline: {
    main_ms: number; transition_ms: number; card_ms: number; tail_ms: number;
    total_ms: number; limit_ms: number | null; over_ms: number;
  };
  effective_cta: string; preview_hash: string; can_confirm: boolean; visual_hash: string; facts_hash: string; scope_hash: string;
  receipt?: { request_id: string; version: number }; historical?: boolean;
  purchase_authorized: false; final_approved: false;
};
export type Media = {
  grant_id: string; media_id: string; kind: "image" | "clip"; name: string; request_id?: string;
  width: number; height: number; duration_ms: number; has_audio: boolean;
};
export type PreviewRequest = Scope & {
  expected_revision: number; expected_profile_revision: number; expected_version: number; draft: Draft;
};
export type Check = { script_checked: boolean; scope_checked: boolean; budget_checked: boolean };
export type WriteRequest = PreviewRequest & Check & { request_id: string; action: Action; preview_hash: string };
export type Upload = Scope & { request_id: string; expected_revision: number; grant_id: string };
const endpoint = (id: string) => "/api/v1/web/commercial/orders/" + encodeURIComponent(id);
const briefs = (id: string) => endpoint(id) + "/briefs";
const media = (id: string) => endpoint(id) + "/brief-media";
const options = () => ({ headers: authHeaders() });

export async function readBrief(order: string, version?: number) {
  return (await client.get<Brief>(briefs(order) + (version === undefined ? "" : "/" + version), options())).data;
}
export async function readBriefReceipt(order: string, requestId: string) {
  return (await client.get<BriefIdentity & { request_id: string; found: boolean; version: number }>(
    briefs(order) + "/requests/" + encodeURIComponent(requestId), options())).data;
}
export async function previewBrief(order: string, body: PreviewRequest) {
  return (await client.post<Brief>(briefs(order) + "/preview", body, options())).data;
}
export async function writeBrief(order: string, body: WriteRequest) {
  return (await client.post<Brief>(briefs(order), body, options())).data;
}
export async function listBriefMedia(order: string) {
  return (await client.get<BriefIdentity & { revision: number; items: Media[] }>(media(order), options())).data;
}
export async function readBriefMedia(order: string, item: Media, signal: AbortSignal) {
  const path = media(order) + "/" + encodeURIComponent(item.grant_id) + "/" + encodeURIComponent(item.media_id);
  return (await client.get<Blob>(path, { ...options(), signal, responseType: "blob", timeout: 120_000 })).data;
}
export async function uploadBriefClip(order: string, params: Upload, file: File) {
  const type = /\.mov$/i.test(file.name) ? "video/quicktime" : "video/mp4";
  return (await client.post<Media>(media(order), file, {
    headers: { ...authHeaders(), "Content-Type": type }, params, timeout: 180_000,
  })).data;
}
