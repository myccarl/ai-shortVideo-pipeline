import { tx } from "@/i18n";
import type { WebProjectDetail, WebProjectEvent } from "@/types/web";

export type Mode = "whole_scene" | "per_shot";
export interface Branch {
  id: string;
  name: string;
  head: number;
  baseline: boolean;
  archived: boolean;
  chosen: boolean;
  chosen_revision?: number;
  meta_version: number;
  parent_id?: string;
  parent_revision?: number;
}
export interface Audit {
  branch_id: string;
  revision: number;
  action: string;
  actor: string;
  created_at: string;
  details: { name: string; new_name?: string };
}
export interface Shot {
  clip_no: number;
  seconds: number;
  visual: string;
  narration: string;
  selected: string;
  refs: string[];
  source: { frame?: string; shot?: string };
  frames: Record<string, { number: number }>;
  takes: Record<string, { media?: { asset_id: string }; frozen_from?: { revision: number } }>;
}
export interface Scene {
  id: string;
  name: string;
  members: string[];
  included?: boolean;
  merge_hint?: { reasons: string[] };
  whole?: { assets: { asset_id: string }[] };
  variants?: Mode[];
}
export interface Snapshot {
  branch_id: string;
  revision: number;
  busy: boolean;
  can_undo: boolean;
  archived: boolean;
  scenes: Scene[];
  shots: Record<string, Shot>;
  subjects: Record<string, string>;
  latest: Record<string, string>;
  prices: Record<string, Partial<Record<Mode, number>>>;
  planned: Record<string, string[]>;
  errors: { code: string; scene_id?: string; shot_id?: string }[];
  unavailable_assets: string[];
  final?: { asset_id: string };
  cut_ready: boolean;
}
export interface Source {
  port: "frame" | "product" | "tail" | "scene_tail" | "output";
  source: string;
  label: string;
}
export const modes = { per_shot: tx("逐镜"), whole_scene: tx("整场") };
const reasons: Record<string, string> = {
  subject: tx("商品变化"),
  script: tx("画面变化"),
  chain: tx("首帧或接续变化"),
  final: tx("视频变化"),
  voice: tx("旁白变化"),
  captions: tx("字幕变化"),
  bgm: tx("待混音（背景音乐未混入）"),
  missing_frame: tx("首帧不可用"),
  missing_video: tx("视频不可用"),
  missing_version: tx("待生成"),
  deleted_subject: tx("商品失效"),
  missing_final: tx("成片缺失"),
  dangling_input: tx("接续断开"),
};
export function issues(d: Snapshot, s?: Scene) {
  const nodes = s ? ["scene:" + s.id, ...s.members.map((k) => "shot:" + k)] : ["final"];
  const errors = d.errors.filter((e) =>
    s ? e.scene_id === s.id || s.members.includes(e.shot_id ?? "") : e.code === "missing_final",
  );
  const codes = [...errors.map((e) => e.code), ...nodes.flatMap((k) => d.planned[k] ?? [])];
  return [...new Set(codes.map((c) => reasons[c] || c))].join(" · ");
}
export function acceptEvent(
  event: WebProjectEvent | undefined,
  pid: string,
  d: Snapshot,
  seen: Map<string, number>,
) {
  if (!event || event.type !== "scene_order" || event.project_id !== pid) return false;
  const p = event.payload;
  if (
    p.branch_id !== d.branch_id ||
    p.revision !== d.revision ||
    typeof p.task_id !== "string" ||
    typeof p.sequence !== "number" ||
    p.sequence <= (seen.get(p.task_id) ?? -1)
  )
    return false;
  seen.set(p.task_id, p.sequence);
  return true;
}
export function layoutKey(pid: string, bid: string) {
  return "studio:" + pid + ":" + bid;
}
export function demoSnapshot(p: WebProjectDetail): Snapshot {
  const shots: Record<string, Shot> = {};
  const scenes = p.shots.map((s, i) => {
    const id = String(i + 1);
    shots[id] = {
      clip_no: s.clip_no,
      seconds: s.duration_sec,
      visual: s.scene_summary,
      narration: s.narration_segment,
      selected: String(s.current_version ?? 1),
      refs: s.subject_refs ?? [],
      source: {},
      frames: {},
      takes: {},
    };
    return { id, members: [id], name: tx("场景 ") + id };
  });
  return {
    branch_id: "demo",
    revision: 1,
    busy: false,
    archived: false,
    can_undo: false,
    scenes,
    shots,
    subjects: Object.fromEntries((p.subjects ?? []).map((s) => [s.id, s.version])),
    latest: {},
    prices: {},
    planned: {},
    errors: [],
    unavailable_assets: [],
    cut_ready: false,
  };
}
