import type { Scope } from "./merchant";
import client from "./client";
import { authHeaders } from "./token";

export type WebVariant = "original" | "card" | "branded";
type TextStatus = "verified" | "derived" | "unknown";
export type PriceEvidence = {
  shot_id: string; origin: string; text: string; amounts: string[];
  status: TextStatus; warning?: string; comparison: "matched" | "review";
};
export type SourceShot = {
  shot_id: string; index: number; type: string; role: string;
  narration: string | null; script_narration?: string | null; onscreen_text: string | null;
  script_onscreen_text?: string | null; onscreen_status?: TextStatus;
  source_verified?: boolean;
  frame_role?: "first_frame" | "backup" | "regenerated" | "unknown";
  clip_method?: "local_motion" | "references" | "image_to_video" | "ken_burns" | "unknown";
  reference_images?: string[];
  source_status?: Partial<Record<"clip" | "frame" | "audio" | "part" | "overlay", "verified" | "unverified" | "missing" | "mismatch">>;
  voice?: string | null; voice_type?: string | null; speed?: number | null; style?: string | null;
  voice_source?: "synthesized" | "reused" | "unknown";
  frame: string | null; clip: string | null; audio: string | null;
  start_ms: number | null; end_ms: number | null; duration_ms: number | null;
  missing: string[]; word_timestamps?: { word: string; start_ms: number; end_ms: number }[];
  clip_duration_ms?: number | null; audio_duration_ms?: number | null;
  freeze_ms?: number | null; trim_ms?: number | null; estimated?: boolean;
  scene_summary?: string; camera?: string; fallback?: string; overlay?: string | null; word_timing_verified?: boolean;
};
export type Span = {
  kind: "shot" | "freeze" | "mixed" | "card" | "brand" | "unknown";
  start_ms: number; end_ms: number; shot_id?: string; estimated?: boolean;
};
export type Source = {
  job_id: string; title: string; variant: WebVariant | "upload"; mode: "shots" | "whole";
  fingerprint: string; duration_ms: number; has_audio: boolean; has_card: boolean; has_brand: boolean;
  voice?: string | null; speed?: number | null; brand?: { kit_name: string; kit_id: string } | null;
  card?: { name: string; price: string; note: string; cta: string; points: { key: string; text: string }[] } | null;
  catalog_title?: string | null; production_title?: string | null; order_title?: string; brief_title?: string;
  price_evidence?: PriceEvidence[]; body_lines?: string[];
  body_offer?: { price: string; note: string; cta: string; status: TextStatus } | null;
  body_offers?: NonNullable<Source["body_offer"]>[];
  cover?: string | null; final: string; warnings: string[]; shots: SourceShot[]; timeline: Span[];
};
export type Identity = Scope & { order_id: string };
export type Asset = { id: string; sha256: string; mime_type: string; size: number };
export type Version = Identity & Source & {
  editor?: Editor;
  reviews?: ReviewRound[];
  project_id: string; source_id: string; version: number; brief_version: number;
  parent_version: number | null; assets: Record<string, Asset>; request_id: string;
  available: boolean; bundle_status?: "verified" | "damaged" | "restricted";
};
export type OrderVersions = Identity & {
  revision: number; brief_version: number; brief_status: string; versions: Version[];
  active_review_id?: string | null; approved_package_id?: string | null;
  approver?: string; unresolved?: number; rounds_used?: number;
  reviews?: ReviewRound[]; reviewers?: Record<number, string[]>;
};
export type Check = Source & {
  preview_hash: string; existing_project_id: string | null; order_id: string;
  brief_version: number; incremental_cny: string;
  parent_version: number | null; existing_brief_version: number | null; reauthorization_of?: number | null;
};
type Fields = Scope & { expected_revision: number; brief_version: number };
export type ImportInput =
  | { fields: Fields & { job_id: string; variant: WebVariant }; file?: undefined }
  | { fields: Fields & { grant_id: string; parent_version: number }; file: File };
export type Confirmation = { request_id: string; preview_hash: string };
type Receipt = Identity & { request_id: string; project_id: string | null; found: boolean };

const root = "/api/v1/web/commercial";
const enc = encodeURIComponent;
const order = (id: string) => root + "/orders/" + enc(id);
const project = (id: string) => root + "/projects/" + enc(id);
const options = () => ({ headers: authHeaders() });

export async function listVersions(id: string) {
  return (await client.get<OrderVersions>(order(id) + "/versions", options())).data;
}
export async function getVersion(id: string) {
  return (await client.get<Version>(project(id), options())).data;
}
export async function getCanvasReceipt(id: string, requestId: string) {
  return (await client.get<Receipt>(order(id) + "/canvas/requests/" + enc(requestId), options())).data;
}
export async function getCanvasMedia(id: string, assetId: string, signal: AbortSignal) {
  return (await client.get<Blob>(project(id) + "/media/" + enc(assetId), {
    ...options(), signal, responseType: "blob", timeout: 180_000,
  })).data;
}
async function submit<T>(id: string, input: ImportInput, confirm?: Confirmation) {
  const path = order(id) + (input.file ? "/media" : "/canvas") + (confirm ? "/confirm" : "/preview");
  const body = { ...input.fields, ...confirm };
  return (await client.post<T>(path, input.file ?? body, {
    timeout: 180_000, ...options(), ...(input.file ? {
      params: body, headers: { ...authHeaders(), "Content-Type": "video/mp4" },
    } : {}),
  })).data;
}
export const inspectSource = (id: string, input: ImportInput) => submit<Check>(id, input);
export const importSource = (id: string, input: ImportInput, confirm: Confirmation) =>
  submit<Version>(id, input, confirm);

export type Adjustment = {
  zoom: number; x: number; y: number; brightness: number; contrast: number; saturation: number;
};
export type Transition = {
  effect: "fade" | "fadeblack" | "wipeleft" | "wiperight" | "slideleft" | "circleopen";
  frames: number;
};
export type Slot = { shot_id: string; origin_id: string; frames: number; transition?: Transition };
export type Cut = {
  origin_id?: string; source_frame?: number; transition?: Transition;
  shot_id: string; start_frame: number; end_frame: number; scene_summary: string;
  script_narration: string; source_id: string | null; model: string | null;
};
export type Cue = { id: string; text: string; start_frame: number; end_frame: number; crossing: boolean };
export type FramePair = [number, number];
export type CaptionTimes = Record<string, FramePair[]>;
export type CaptionStyle = { preset: "white" | "warm" | "box"; size: number; x: number; y: number };
export type Dialogue = { captions: Record<string, string>; gain_db: number; mute: boolean; take: string };
export type Picture = {
  source: "original" | "photo" | "image" | "video";
  motion: "push" | "pull" | "left" | "right" | "still";
  zoom: number; amount: number; x: number; y: number; start_ms: number; digest: string;
};
export async function encodeMedia(bytes: Uint8Array<ArrayBuffer>) {
  const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  let raw = "";
  for (let i = 0; i < bytes.length; i += 16384) raw += String.fromCharCode(...bytes.subarray(i, i + 16384));
  return { data: btoa(raw), digest: Array.from(hash, b => b.toString(16).padStart(2, "0")).join("") };
}

export type PictureUpload = { data: string; authorized: boolean };
export type Proposal = { picture: Picture; upload?: PictureUpload };
export type ShotEffect = { take: string; gain_db: number; offset_frames: number };
export type Soundtrack = { music_db: number; mute_music: boolean; effects: Record<string, ShotEffect> };
export type Changes = {
  caption_times?: CaptionTimes;
  caption_styles?: Record<string, CaptionStyle>;
  soundtrack?: Soundtrack;
  sequence?: Slot[];
  pictures?: Record<string, Picture>; media?: Record<string, PictureUpload>;
  dialogue: Record<string, Dialogue>;
  recordings: Record<string, { wav: string; authorized: boolean }>;
};
export type Editor = {
  master_shots?: Cut[]; photo_origins?: string[];
  photo_shots?: string[]; pictures_hash?: string; pictures?: Record<string, Picture>;
  music_hash?: string; soundtrack?: Soundtrack;
  caption_times?: CaptionTimes;
  caption_styles?: Changes["caption_styles"];
  cues?: Record<string, Cue[]>; dialogue?: Changes["dialogue"];
  original: string; master_id: string; master_asset: string; master_version: number; fps: number;
  shots: Cut[]; adjustments: Record<string, Adjustment>; latest: number; editable: boolean;
  revision: number; link_hash: string;
};
function recipe(source: Version, editor: Editor, adjustments: Editor["adjustments"], requestId: string, changes?: Changes) {
  const body = {
    actor_id: source.actor_id, workspace_id: source.workspace_id, request_id: requestId,
    expected_revision: editor.revision, brief_version: source.brief_version, parent_version: source.version,
    link_hash: editor.link_hash, adjustments, ...changes,
  };
  return body;
}
const editPath = (source: Version) => order(source.order_id) + "/projects/" + enc(source.project_id);
export async function audition(source: Version, editor: Editor, adjustments: Editor["adjustments"], shot: string,
                               changes: Changes, signal: AbortSignal) {
  const body = recipe(source, editor, adjustments, crypto.randomUUID(), changes);
  return (await client.post<Blob>(editPath(source) + "/audition/" + enc(shot), body,
    { ...options(), timeout: 120_000, responseType: "blob", signal })).data;
}
export async function refineVersion(source: Version, editor: Editor, adjustments: Editor["adjustments"],
                                    requestId: string, changes?: Changes) {
  const body = recipe(source, editor, adjustments, requestId, changes);
  return (await client.post<Version>(editPath(source) + "/refine",
    body, { ...options(), timeout: 240_000 })).data;
}

export type Handling = { status: "pending" | "working" | "done" | "skipped" | "clarify"; result?: string; new_ms?: number; merged_into?: number; actor_id: string; at: string };
export type ReviewNote = import("@/review/notes").Note & { spans: Span[] };
export type ReviewRound = {
  id: string; version: number; reviewer: string; created_at: string; expires_at: string;
  package?: import("./delivery").Packet; revoked: boolean; message: string; previous_version?: number | null; confirmed_at?: string | null;
  feedback: null | { submitted_at: string; source: { kind: "link" | "offline"; evidence?: string; actor_id?: string };
    comments: ReviewNote[]; handling?: Record<number, Handling> };
};
export async function inviteReviewer(state: OrderVersions, version: number, reviewer: string, hours: number,
  message: string, key: string, request_id: string, previous_id?: string) {
  return (await client.post<ReviewRound>(order(state.order_id) + "/reviews", {
    actor_id: state.actor_id, workspace_id: state.workspace_id, expected_revision: state.revision,
    request_id, version, reviewer, hours, message, previous_id,
  }, { headers: { ...authHeaders(), "X-Review-Invite": key } })).data;
}
export async function revokeReview(id: string, round: string) {
  await client.post(order(id) + "/reviews/" + enc(round) + "/revoke", {}, options());
}
export async function recordReview(id: string, round: string, evidence: string, text: string, request_id: string) {
  await client.post(order(id) + "/reviews/" + enc(round) + "/record",
    { evidence, request_id, comments: [{ text, category: "其他" }] }, options());
}

export async function setCommentStatus(id: string, round: string, index: number, status: Handling["status"], result?: string, new_ms?: number, merged_into?: number) {
  return (await client.post<Handling>(order(id) + "/reviews/" + enc(round) + "/comments/" + index + "/status",
    { status, result, new_ms, merged_into }, options())).data;
}
