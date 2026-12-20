import client from "./client";
import { authHeaders } from "./webApi";

export type Stage = "frame" | "video";
export type Mode = "off" | "observe" | "auto" | "paused";
export type Verdict = "accepted" | "rejected" | "mismatch";
export interface Settings {
  min_score: number;
  min_margin: number;
  max_candidates: number;
  sample_percent: number;
  retry_enabled: boolean;
  extra_limit_cny: number;
}
export interface AuditRow {
  id: number;
  kind: string;
  project_id: string | null;
  index: number | null;
  actor: string;
  created_at: string;
  revision: number;
  sampled: boolean;
  details: { reason?: string; note?: string; chosen?: number; score?: number; margin?: number;
    mode?: Mode; would_pass?: boolean; simulated?: boolean; batch?: string; refs?: { title: string; version: string }[] };
  inspection?: { result: Verdict; note: string } | null;
}
export interface ApprovalReport {
  policy: { mode: Mode; settings: Settings; revision: number; reason: string };
  target: { model: string; reviewer: string; rule: string };
  evidence: { samples: number; covered: number; hits: number; coverage: number | null; agreement: number | null;
    coverage_ci: number[] | null; agreement_ci: number[] | null; ready: boolean };
  counts: Record<string, number>;
  sampled: number;
  reviewed: number;
  would_pass: number;
  items: AuditRow[];
  page: number;
  more: boolean;
}

const base = (ws: string, stage: Stage) =>
  "/api/v1/web/admin/workspaces/" + encodeURIComponent(ws) + "/approvals/" + stage;

export async function getApprovals(ws: string, stage: Stage, page: number, samples: boolean) {
  return (await client.get<ApprovalReport>(base(ws, stage), {
    headers: authHeaders(), params: { page, samples_only: samples, size: 10 },
  })).data;
}
export function saveApproval(ws: string, stage: Stage, body: Settings & { mode: Mode; revision: number; calibrated: boolean }) {
  return client.put(base(ws, stage), body, { headers: authHeaders() });
}
export function inspectApproval(ws: string, stage: Stage, id: number, result: Verdict, note: string) {
  return client.post(base(ws, stage) + "/" + id + "/inspect", { result, note }, { headers: authHeaders() });
}
export async function inspectionMedia(ws: string, stage: Stage, id: number, ref?: number) {
  const response = await client.get<Blob>(base(ws, stage) + "/" + id + "/media", {
    headers: authHeaders(), responseType: "blob", params: { ref },
  });
  return URL.createObjectURL(response.data);
}
export function setVeto(project: string, index: number, stage: Stage, veto: boolean) {
  return client.post("/api/v1/web/projects/" + encodeURIComponent(project) + "/clips/" + index + "/approval/" + stage,
    null, { headers: authHeaders(), params: { veto } });
}
