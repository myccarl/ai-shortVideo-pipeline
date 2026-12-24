// 项目画布（v2）：把工作台的镜头 / 版本数据摆成节点图。
// 每个镜头一行：文案节点 → 首帧图节点（有的话）→ 视频版本节点（一图分叉多版本），右侧汇到成片节点。
// 纯函数，便于测试；节点位置可被用户拖动后的保存值覆盖。
import { tx } from "@/i18n";
import type { Edge, Node } from "@vue-flow/core";
import { buildAuthorizedAssetUrl } from "@/api/webApi";
import type { StudioShot, StudioVersion } from "@/components/studio/studioTypes";
import type { ProductSubject, ProjectCharacter } from "@/types/web";

export interface SubjectNodeData {
  kind: "subject";
  subject: ProductSubject;
  count: number;
}

export interface CharacterNodeData {
  kind: "character";
  character: ProjectCharacter;
  imageUrl: string;
  count: number;
}

export type CanvasNodeKind = "character" | "subject" | "text" | "frame" | "video" | "final";

// Use the same authored text for a finished shot's node and its edit/undo baseline.
export function visualOf(shot: StudioShot): string {
  return shot.raw.script_editable ? shot.scene : shot.raw.kling_prompt || shot.raw.image_prompt || shot.scene;
}

/** 在用的这一版是不是样片 */
export const usesDraft = (shot: StudioShot): boolean =>
  shot.versions.some((v) => v.n === shot.currentVersion && v.tier === "draft");

export interface TextNodeData {
  kind: "text";
  shot: StudioShot;
  /** 角色 / 商品的线直接连到文案（这一镜没有首帧节点） */
  assetTarget?: boolean;
}

export interface FrameNodeData {
  kind: "frame";
  shot: StudioShot;
  /** "" = 还没有首帧（还能先出几张挑） */
  url: string;
  /** 出过几张可挑的首帧 */
  optionCount: number;
  /** 还没挑时在节点里平铺的缩略图（最近 4 张） */
  optionUrls: string[];
  /** 挑中的是第几张（0 = 自动） */
  picked: number;
  /** 还能出图 / 挑图 */
  pickable: boolean;
  assetTarget?: boolean;
}

export interface VideoNodeData {
  kind: "video";
  shot: StudioShot;
  /** null = 还没生成的占位节点 */
  version: StudioVersion | null;
  isCurrent: boolean;
  vertical: boolean;
}

export interface FinalNodeData {
  kind: "final";
  url: string;
  shotCount: number;
  totalDuration: number;
  /** 在用的版本里还有几镜是样片 */
  draftCount?: number;
  vertical: boolean;
}

export type CanvasNodeData = CharacterNodeData | SubjectNodeData | TextNodeData | FrameNodeData | VideoNodeData | FinalNodeData;

export type SavedPositions = Record<string, { x: number; y: number }>;

export interface GraphInput {
  shots: StudioShot[];
  subjects?: ProductSubject[];
  character?: ProjectCharacter | null;
  characterImage?: string;
  finalUrl: string;
  aspectRatio: string;
  positions?: SavedPositions;
}

export const TEXT_W = 260;
export const FRAME_W = 200;
export const VIDEO_W_VERTICAL = 160;
export const VIDEO_W_LANDSCAPE = 240;
const GAP_X = 60;

export function isVertical(aspectRatio: string): boolean {
  const [w, h] = aspectRatio.split(":").map(Number);
  return !!w && !!h && h > w;
}

export const subjectId = (id: string): string => `subject-${id}`;
export const textId = (index: number): string => `text-${index}`;
export const frameId = (index: number): string => `frame-${index}`;
export const videoId = (index: number, n: number | null): string => `video-${index}-${n ?? "pending"}`;
export const FINAL_ID = "final";
export const CHARACTER_ID = "character";
const ASSET_X = -320;
const CHARACTER_H = 410;
/** 素材列里每种节点占的高度 */
const ASSET_H = { product: 246, place: 206, prop: 122 } as const;
const ASSET_ORDER = { product: 0, place: 1, prop: 2 } as const;

/** 节点 id → 镜头下标（成片返回 null） */
export function shotIndexOf(nodeId: string): number | null {
  const m = /^(?:text|frame|video)-(\d+)/.exec(nodeId);
  return m ? Number(m[1]) : null;
}

export function buildCanvasGraph(input: GraphInput): { nodes: Node<CanvasNodeData>[]; edges: Edge[] } {
  const vertical = isVertical(input.aspectRatio);
  const videoW = vertical ? VIDEO_W_VERTICAL : VIDEO_W_LANDSCAPE;
  const products = [...(input.subjects ?? [])].sort((a, b) => ASSET_ORDER[a.kind] - ASSET_ORDER[b.kind]);
  const rowH = (vertical ? 360 : 230) + (products.length || input.character ? 94 : 0);
  const saved = input.positions ?? {};
  const nodes: Node<CanvasNodeData>[] = [];
  const edges: Edge[] = [];
  const place = (id: string, x: number, y: number) => saved[id] ?? { x, y };

  const showsFrame = (s: StudioShot): boolean =>
    !!s.raw.first_frame_url || !!s.raw.frame_pickable || !!s.raw.frame_options?.length;
  const hasAnyFrame = input.shots.some(showsFrame);
  const videoX0 = TEXT_W + GAP_X + (hasAnyFrame ? FRAME_W + GAP_X : 0);
  let maxVersions = 1;
  const currentNodeByShot = new Map<number, string>();

  // 角色的参考图会用在每一个镜头上
  if (input.character) {
    nodes.push({
      id: CHARACTER_ID, type: "character", position: place(CHARACTER_ID, ASSET_X, 0),
      data: { kind: "character", character: input.character, imageUrl: input.characterImage ?? "", count: input.shots.length },
    });
  }
  const lane0 = input.character ? 1 : 0;
  // 素材多了就把走线挤紧一点，不让它们压到文案和上一行
  const assets = lane0 + products.length;
  const laneOf = (i: number): number => (assets > 4 ? (i * 3) / (assets - 1) : i);
  let assetY = lane0 * CHARACTER_H;
  products.forEach((subject) => {
    const id = subjectId(subject.id);
    const count = input.shots.filter((s) => s.raw.subject_refs?.includes(subject.id)).length;
    nodes.push({
      id, type: subject.kind === "product" ? "subject" : "material", position: place(id, ASSET_X, assetY),
      data: { kind: "subject", subject, count },
    });
    assetY += ASSET_H[subject.kind];
  });

  input.shots.forEach((shot, row) => {
    const y = row * rowH;
    const tId = textId(shot.index);
    const text: TextNodeData = { kind: "text", shot };
    const hasAssets = !!input.character || !!shot.raw.subject_refs?.length;
    if (!showsFrame(shot) && hasAssets) text.assetTarget = true;
    nodes.push({ id: tId, type: "text", position: place(tId, 0, y), data: text });

    let source = tId;
    if (showsFrame(shot)) {
      const fId = frameId(shot.index);
      nodes.push({
        id: fId,
        type: "frame",
        position: place(fId, TEXT_W + GAP_X, y),
        data: {
          kind: "frame",
          shot,
          url: shot.raw.first_frame_url ? buildAuthorizedAssetUrl(shot.raw.first_frame_url) : "",
          optionCount: shot.raw.frame_options?.length ?? 0,
          optionUrls: (shot.raw.frame_options ?? []).slice(-4).map((o) => buildAuthorizedAssetUrl(o.url)),
          picked: shot.raw.frame_pick ?? 0,
          pickable: !!shot.raw.frame_pickable,
          assetTarget: hasAssets,
        },
      });
      edges.push({ id: `e-${tId}-${fId}`, source: tId, target: fId, type: "default" });
      source = fId;
    }

    if (input.character) {
      const stale = !!shot.raw.character_stale;
      edges.push({
        id: `character-${shot.index}`,
        source: CHARACTER_ID,
        target: source,
        targetHandle: "asset",
        type: "subject",
        data: { lane: 0 },
        class: stale ? "edge-character edge-asset-stale" : "edge-character",
        label: stale ? tx("定妆照换了") : undefined,
      });
    }
    // 一个镜头有几样场景道具要更新时，只标一次，免得标签叠在一起
    const firstStale = products.find((p) => p.kind !== "product" && shot.raw.subject_stale?.includes(p.id))?.id;
    for (const [lane, product] of products.entries()) {
      if (!shot.raw.subject_refs?.includes(product.id)) continue;
      const stale = shot.raw.subject_stale?.includes(product.id);
      const kind = product.kind === "product" ? "edge-subject" : "edge-material";
      edges.push({
        id: `product-${product.id}-${shot.index}`,
        source: subjectId(product.id),
        target: source,
        targetHandle: "asset",
        type: "subject",
        data: { lane: laneOf(lane + lane0) },
        class: stale ? `${kind} ${kind}-stale edge-asset-stale` : kind,
        label: !stale ? undefined : product.kind === "product" ? tx("商品换了图") : product.id === firstStale ? tx("待更新") : undefined,
      });
    }

    const versions: (StudioVersion | null)[] = shot.versions.length ? shot.versions : [null];
    maxVersions = Math.max(maxVersions, versions.length);
    versions.forEach((v, k) => {
      const vId = videoId(shot.index, v?.n ?? null);
      const isCurrent = v === null || v.n === shot.currentVersion;
      if (isCurrent) currentNodeByShot.set(shot.index, vId);
      nodes.push({
        id: vId,
        type: "video",
        position: place(vId, videoX0 + k * (videoW + 24), y),
        data: { kind: "video", shot, version: v, isCurrent, vertical },
      });
      edges.push({
        id: `e-${source}-${vId}`,
        source,
        target: vId,
        type: "default",
        class: isCurrent && v ? "edge-current" : v ? "" : "edge-pending",
      });
    });

    // 首帧接上一镜尾帧：画一条虚线，从上一镜当前版本连到本镜当前版本
    if (shot.raw.first_frame_source === "chain" && row > 0) {
      const prev = currentNodeByShot.get(input.shots[row - 1].index);
      const cur = currentNodeByShot.get(shot.index);
      if (prev && cur) {
        edges.push({
          id: `chain-${prev}-${cur}`,
          source: prev,
          target: cur,
          type: "default",
          class: shot.raw.chain_stale ? "edge-chain edge-chain-stale" : "edge-chain",
          label: shot.raw.chain_stale ? tx("接不上 · 上一镜换了版本") : tx("尾帧接续"),
        });
      }
    }
  });

  if (input.shots.length) {
    const finalX = videoX0 + maxVersions * (videoW + 24) + 120;
    const finalY = Math.max(0, ((input.shots.length - 1) * rowH) / 2);
    nodes.push({
      id: FINAL_ID,
      type: "final",
      position: place(FINAL_ID, finalX, finalY),
      data: {
        kind: "final",
        url: input.finalUrl,
        shotCount: input.shots.length,
        totalDuration: input.shots.reduce((a, s) => a + s.duration, 0),
        draftCount: input.shots.filter(usesDraft).length,
        vertical,
      },
    });
    for (const shot of input.shots) {
      const cur = currentNodeByShot.get(shot.index);
      if (!cur) continue;
      edges.push({
        id: `e-${cur}-final`,
        source: cur,
        target: FINAL_ID,
        type: "default",
        class: input.finalUrl ? "edge-final" : "edge-pending",
      });
    }
  }

  return { nodes, edges };
}

// ── 节点位置持久化（本机 localStorage，按项目）──
const storageKey = (projectId: string): string => `sl-canvas-layout:${projectId}`;

export function loadPositions(projectId: string): SavedPositions {
  try {
    const raw = localStorage.getItem(storageKey(projectId));
    const parsed = raw ? (JSON.parse(raw) as unknown) : null;
    return parsed && typeof parsed === "object" ? (parsed as SavedPositions) : {};
  } catch {
    return {};
  }
}

export function savePositions(projectId: string, positions: SavedPositions): void {
  try {
    localStorage.setItem(storageKey(projectId), JSON.stringify(positions));
  } catch {
    /* 存不下就算了：下次按默认布局 */
  }
}

export function clearPositions(projectId: string): void {
  try {
    localStorage.removeItem(storageKey(projectId));
  } catch {
    /* ignore */
  }
}
