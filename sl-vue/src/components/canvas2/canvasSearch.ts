// 画布搜索：在镜头文案、画面、改动说明、分组和素材名里找。纯函数，便于测试。
import { tx } from "@/i18n";
import type { StudioShot } from "@/components/studio/studioTypes";
import type { ProductSubject, ProjectCharacter } from "@/types/web";
import { CHARACTER_ID, sectionId, subjectId, usesDraft, visualOf } from "./canvasGraph";
import { groupOf, type ShotGroup } from "./canvasGroups";

export interface SearchInput {
  shots: StudioShot[];
  subjects: ProductSubject[];
  character: ProjectCharacter | null;
  groups: ShotGroup[];
}
export type SearchFilter = "review" | "stale" | "draft";
export interface SearchHit {
  id: string;
  kind: "shot" | "group" | "character" | "product" | "place" | "prop";
  title: string;
  about: string;
  /** 镜头下标（kind = shot） */
  index?: number;
  thumb?: string;
}

export const needsUpdate = (s: StudioShot): boolean =>
  !!(s.raw.subject_stale?.length || s.raw.character_stale || s.raw.chain_stale || s.raw.script_stale || s.raw.frame_pick_stale);

export const FILTERS: Record<SearchFilter, (s: StudioShot) => boolean> = {
  review: (s) => s.isReviewing,
  stale: needsUpdate,
  draft: usesDraft,
};

const fold = (s: string): string => s.normalize("NFKC").toLowerCase();

export function searchCanvas(input: SearchInput, query: string, filter: SearchFilter | null = null): SearchHit[] {
  const words = fold(query).split(/\s+/).filter(Boolean);
  const match = (...fields: string[]): boolean => {
    const text = fold(fields.join("\n"));
    return words.every((w) => text.includes(w));
  };
  // 只输数字，或“镜头 3”：直接按镜号找
  const no = /^(?:镜头|shot|кадр|#)?\s*(\d+)$/.exec(fold(query).trim());

  const shots = input.shots
    .filter((s) => !filter || FILTERS[filter](s))
    .filter((s) => (no && s.no === Number(no[1])) || match(
      s.narration, s.scene, visualOf(s), s.raw.location ?? "", groupOf(input.groups, s.index)?.name ?? "",
      ...s.versions.map((v) => v.note),
      ...input.subjects.filter((m) => s.raw.subject_refs?.includes(m.id)).map((m) => m.title),
    ));
  if (no) shots.sort((a, b) => Number(b.no === Number(no[1])) - Number(a.no === Number(no[1])));
  const hits: SearchHit[] = shots.map((s) => ({
    id: `shot-${s.index}`, kind: "shot", index: s.index, title: tx("镜头 {0}", [s.no]), about: s.narration || visualOf(s), thumb: s.thumbUrl,
  }));
  if (filter) return hits;

  const others: SearchHit[] = [];
  for (const g of input.groups) {
    if (match(g.name)) {
      const count = input.shots.filter((s) => s.index >= g.from && s.index <= g.to).length;
      others.push({ id: sectionId(g.id), kind: "group", title: g.name, about: tx("{0} 个镜头", [count]) });
    }
  }
  const c = input.character;
  if (c && match(c.title, c.description)) others.push({ id: CHARACTER_ID, kind: "character", title: c.title, about: c.description });
  for (const m of input.subjects) {
    if (match(m.title, m.appearance)) others.push({ id: subjectId(m.id), kind: m.kind, title: m.title, about: m.appearance });
  }
  return words.length ? [...others, ...hits] : [...hits, ...others];
}
