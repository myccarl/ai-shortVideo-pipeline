// W2 工作台（D 布局）共用的视图模型
import { tx } from "@/i18n";
import { buildAuthorizedAssetUrl } from "@/api/webApi";
import type { WebProjectDetail, WebShot } from "@/types/web";

export interface StudioVersion {
  n: number;
  note: string;
  url: string;
  costCny: number;
  createdAt: string;
  /** 同一次「出几版」生成的候选共享一个批次号；单独生成的为空 */
  batch: string;
  comparisonId?: string | null;
  /** draft = 样片；final = 由样片出的正片 */
  tier?: "" | "draft" | "final";
}

export interface StudioShot {
  raw: WebShot;
  index: number;
  no: number;
  status: string;
  duration: number;
  narration: string;
  scene: string;
  versions: StudioVersion[];
  currentVersion: number;
  thumbUrl: string;
  isReviewing: boolean;
}

/** 选中项：镜头下标，或 "final" 表示完整成片 */
export type StudioSelection = number | "final";

export function toStudioShots(project: WebProjectDetail): StudioShot[] {
  return project.shots.map((s) => {
    let versions: StudioVersion[] = (s.versions ?? []).map((v) => ({
      n: v.n,
      note: v.note,
      url: buildAuthorizedAssetUrl(v.url),
      costCny: v.cost_cny,
      createdAt: v.created_at,
      batch: v.batch ?? "",
      comparisonId: v.comparison_id,
      tier: v.tier,
    }));
    // 旧项目没有版本记录：把当前预览当作 v1
    if (!versions.length && s.preview_url) {
      versions = [{ n: 1, note: tx("初版"), url: buildAuthorizedAssetUrl(s.preview_url), costCny: s.estimated_cost_cny, createdAt: "", batch: "" }];
    }
    const currentVersion = s.current_version || versions[versions.length - 1]?.n || 0;
    const current = versions.find((v) => v.n === currentVersion) ?? versions[versions.length - 1];
    return {
      raw: s,
      index: s.index,
      no: s.clip_no,
      status: s.status,
      duration: s.duration_sec,
      narration: s.narration_segment,
      scene: s.scene_summary || s.kling_prompt || s.image_prompt,
      versions,
      currentVersion,
      thumbUrl: current?.url ?? "",
      isReviewing: project.status === "reviewing" && project.current_review_index === s.index,
    };
  });
}

/** 最近一批「出几版」的候选（至少 2 个才算一批）；没有则为空 */
export function latestBatch(shot: StudioShot): StudioVersion[] {
  const last = shot.versions[shot.versions.length - 1];
  if (!last?.batch) return [];
  const batch = shot.versions.filter((v) => v.batch === last.batch && v.comparisonId === last.comparisonId);
  return batch.length > 1 ? batch : [];
}

export const QUICK_HINTS = [
  tx("人物近一点"), tx("镜头远一点"), tx("更真实"), tx("更戏剧"), tx("不要文字"), tx("亮一点"), tx("暗一点"),
  tx("暖色调"), tx("冷色调"), tx("更有动感"), tx("固定镜头"), tx("换个主角"), tx("换个场景"),
];

export function playOnHover(e: Event): void {
  void (e.target as HTMLVideoElement).play().catch(() => undefined);
}

export function pauseOnLeave(e: Event): void {
  (e.target as HTMLVideoElement).pause();
}
