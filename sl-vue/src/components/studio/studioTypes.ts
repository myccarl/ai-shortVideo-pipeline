// W2 工作台（D 布局）共用的视图模型
import { buildAuthorizedAssetUrl } from "@/api/webApi";
import type { WebProjectDetail, WebShot } from "@/types/web";

export interface StudioVersion {
  n: number;
  note: string;
  url: string;
  costCny: number;
  createdAt: string;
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
    }));
    // 旧项目没有版本记录：把当前预览当作 v1
    if (!versions.length && s.preview_url) {
      versions = [{ n: 1, note: "初版", url: buildAuthorizedAssetUrl(s.preview_url), costCny: s.estimated_cost_cny, createdAt: "" }];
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

export const QUICK_HINTS = [
  "人物近一点", "镜头远一点", "更真实", "更戏剧", "不要文字", "亮一点", "暗一点",
  "暖色调", "冷色调", "更有动感", "固定镜头", "换个主角", "换个场景",
];

export function playOnHover(e: Event): void {
  void (e.target as HTMLVideoElement).play().catch(() => undefined);
}

export function pauseOnLeave(e: Event): void {
  (e.target as HTMLVideoElement).pause();
}
