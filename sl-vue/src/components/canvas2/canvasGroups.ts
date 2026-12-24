// 镜头分组：把相邻的几镜归成一段（开场 / 正文 / 收尾），可以整段收起。
// 只影响画布怎么看，不改分镜；和节点位置一样按项目存在本机。
import type { StudioShot } from "@/components/studio/studioTypes";
import type { ProductSubject } from "@/types/web";

export interface ShotGroup {
  id: string;
  name: string;
  /** 首尾镜头的下标，含两端 */
  from: number;
  to: number;
  collapsed: boolean;
}

export const inGroup = (g: ShotGroup, index: number): boolean => index >= g.from && index <= g.to;
export const groupOf = (groups: ShotGroup[], index: number): ShotGroup | undefined => groups.find((g) => inGroup(g, index));

function newId(groups: ShotGroup[]): string {
  let n = groups.length + 1;
  while (groups.some((g) => g.id === `g${n}`)) n += 1;
  return `g${n}`;
}

/** 加一组；和旧的重叠时，旧组让出重叠的镜头，让没了就去掉 */
export function addGroup(groups: ShotGroup[], a: number, b: number, name: string): ShotGroup[] {
  const from = Math.min(a, b);
  const to = Math.max(a, b);
  const kept = groups.flatMap((g) => {
    if (g.to < from || g.from > to) return [g];
    if (g.from < from) return [{ ...g, to: from - 1 }];
    if (g.to > to) return [{ ...g, from: to + 1 }];
    return [];
  });
  return [...kept, { id: newId(groups), name, from, to, collapsed: false }].sort((x, y) => x.from - y.from);
}

/** 按场景分：先看人放的场景素材，再看分镜写的地点；相邻同场景的归一段。分不出两段以上就返回空 */
export function groupsByPlace(shots: StudioShot[], subjects: ProductSubject[]): ShotGroup[] {
  const places = subjects.filter((s) => s.kind === "place");
  const placeOf = (s: StudioShot): string =>
    places.find((p) => s.raw.subject_refs?.includes(p.id))?.title || s.raw.location || "";
  const out: ShotGroup[] = [];
  let last = "";
  for (const s of shots) {
    const name = placeOf(s);
    if (name && name === last) out[out.length - 1].to = s.index;
    else if (name) out.push({ id: `g${out.length + 1}`, name, from: s.index, to: s.index, collapsed: false });
    last = name;
  }
  return out.length > 1 ? out : [];
}

/** 分镜变少后，收掉多出来的部分 */
export function fitGroups(groups: ShotGroup[], shots: StudioShot[]): ShotGroup[] {
  return groups.filter((g) => shots.some((s) => inGroup(g, s.index)));
}

const storageKey = (projectId: string): string => `sl-canvas-groups:${projectId}`;

export function loadGroups(projectId: string): ShotGroup[] {
  try {
    const parsed = JSON.parse(localStorage.getItem(storageKey(projectId)) ?? "[]") as unknown;
    if (!Array.isArray(parsed)) return [];
    return (parsed as ShotGroup[]).filter((g) =>
      g && typeof g.id === "string" && typeof g.name === "string" && Number.isInteger(g.from) && Number.isInteger(g.to) && g.from <= g.to);
  } catch {
    return [];
  }
}

export function saveGroups(projectId: string, groups: ShotGroup[]): void {
  try {
    if (groups.length) localStorage.setItem(storageKey(projectId), JSON.stringify(groups));
    else localStorage.removeItem(storageKey(projectId));
  } catch {
    /* 存不下就算了：下次重新分 */
  }
}
