import { mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it } from "vitest";
import CanvasSearch from "@/components/canvas2/CanvasSearch.vue";
import GroupName from "@/components/canvas2/GroupName.vue";
import ShotList from "@/components/canvas2/ShotList.vue";
import { buildCanvasGraph, FINAL_ID, sectionId, type SectionNodeData } from "@/components/canvas2/canvasGraph";
import { addGroup, fitGroups, groupsByPlace, loadGroups, saveGroups, type ShotGroup } from "@/components/canvas2/canvasGroups";
import { mapFrame } from "@/components/canvas2/canvasMap";
import { searchCanvas } from "@/components/canvas2/canvasSearch";
import type { StudioShot } from "@/components/studio/studioTypes";
import type { ProductSubject, WebShot } from "@/types/web";

function shot(index: number, raw: Partial<WebShot> = {}, extra: Partial<StudioShot> = {}): StudioShot {
  return {
    index, no: index + 1, status: "locked", duration: 5, narration: `旁白${index + 1}`, scene: "", versions: [], currentVersion: 0,
    thumbUrl: "", isReviewing: false, raw: { index, image_prompt: "", kling_prompt: "", ...raw } as WebShot, ...extra,
  };
}
const group = (id: string, from: number, to: number, collapsed = false): ShotGroup => ({ id, name: id, from, to, collapsed });
const spans = (gs: ShotGroup[]) => gs.map((g) => [g.from, g.to]);
const five = [0, 1, 2, 3, 4].map((i) => shot(i));

describe("镜头分组", () => {
  beforeEach(() => localStorage.clear());

  it("反着点也行；和旧组重叠时旧组让出镜头，编号不重复", () => {
    let gs = addGroup([], 3, 0, "一");
    expect(spans(gs)).toEqual([[0, 3]]);
    gs = addGroup(gs, 2, 4, "二");
    expect(spans(gs)).toEqual([[0, 1], [2, 4]]);
    gs = addGroup(gs, 0, 1, "三");
    expect(spans(gs)).toEqual([[0, 1], [2, 4]]);
    expect(new Set(gs.map((g) => g.id)).size).toBe(2);
  });

  it("按场景分：人放的场景优先，相邻同场景归一段，只有一处就不分", () => {
    const cafe = { id: "m_1", kind: "place", title: "咖啡馆", appearance: "" } as ProductSubject;
    const shots = [shot(0, { location: "海边" }), shot(1, { location: "海边" }), shot(2, { location: "海边", subject_refs: ["m_1"] }), shot(3), shot(4, { location: "海边" })];
    expect(groupsByPlace(shots, [cafe]).map((g) => [g.name, g.from, g.to])).toEqual([["海边", 0, 1], ["咖啡馆", 2, 2], ["海边", 4, 4]]);
    expect(groupsByPlace(shots.slice(0, 2), [cafe])).toEqual([]);
  });

  it("按项目存取，坏数据和已不存在的镜头不影响画布", () => {
    saveGroups("p", [group("a", 0, 1), group("b", 7, 9)]);
    expect(loadGroups("other")).toEqual([]);
    expect(fitGroups(loadGroups("p"), five).map((g) => g.id)).toEqual(["a"]);
    localStorage.setItem("sl-canvas-groups:p", '[null,{"id":1},{"id":"x","name":"x","from":3,"to":1}]');
    expect(loadGroups("p")).toEqual([]);
    localStorage.setItem("sl-canvas-groups:p", "{oops");
    expect(loadGroups("p")).toEqual([]);
  });

  it("展开时框住组里的节点，组外的不碰到", () => {
    const { nodes } = buildCanvasGraph({ shots: five, finalUrl: "", aspectRatio: "9:16", groups: [group("a", 1, 2)] });
    const box = nodes.find((n) => n.id === sectionId("a"))!;
    const { width, height } = box.data as SectionNodeData;
    const y = (i: number) => nodes.find((n) => n.id === `text-${i}`)!.position.y;
    expect(box.position.y).toBeGreaterThan(y(0) + 300);
    expect(box.position.y).toBeLessThan(y(1));
    expect(box.position.y + height).toBeGreaterThan(y(2) + 300);
    expect(box.position.y + height).toBeLessThan(y(3));
    expect(width).toBeGreaterThan(400);
  });

  it("收起后镜头换成一张卡片，线并成一条，不留断线", () => {
    const shots = five.map((s) => shot(s.index, { first_frame_source: "chain", subject_refs: ["m_1"], subject_stale: s.index === 2 ? ["m_1"] : [] }));
    const cafe = { id: "m_1", kind: "place", title: "咖啡馆", appearance: "" } as ProductSubject;
    const { nodes, edges } = buildCanvasGraph({ shots, subjects: [cafe], finalUrl: "", aspectRatio: "9:16", groups: [group("a", 1, 3, true)] });
    const ids = nodes.map((n) => n.id);
    expect(ids.filter((i) => i.startsWith("text-"))).toEqual(["text-0", "text-4"]);
    expect(edges.every((e) => ids.includes(e.source) && ids.includes(e.target) && e.source !== e.target)).toBe(true);
    expect(new Set(edges.map((e) => e.id)).size).toBe(edges.length);
    expect(edges.filter((e) => e.source === sectionId("a") && e.target === FINAL_ID)).toHaveLength(1);
    // 组里有一镜待更新，收起后也看得出来
    expect(edges.find((e) => e.target === sectionId("a") && e.source.includes("m_1"))?.class).toContain("stale");
  });

  it("列表里点第一镜和最后一镜成组；收起的组不列镜头", async () => {
    const w = mount(ShotList, { props: { shots: five, groups: [group("a", 3, 4, true)], selected: null, canGroupByPlace: false } });
    expect(w.find('[data-testid="cv-list-shot-3"]').exists()).toBe(false);
    await w.get('[data-testid="cv-group-start"]').trigger("click");
    expect(w.find('[data-testid="cv-list-shot-3"]').exists()).toBe(true); // 分组时要能点到
    await w.get('[data-testid="cv-list-shot-0"]').trigger("click");
    await w.get('[data-testid="cv-list-shot-2"]').trigger("click");
    expect(w.emitted("group")).toEqual([[0, 2]]);
    expect(w.emitted("focus")).toBeUndefined();
    await w.get('[data-testid="cv-list-shot-1"]').trigger("click");
    expect(w.emitted("focus")).toEqual([[1]]);
  });

  it("改名：回车保存一次，Esc 和空名不改", async () => {
    const w = mount(GroupName, { props: { name: "开场" }, attachTo: document.body });
    const edit = async (v: string, key: string) => {
      await w.get("button").trigger("click");
      await w.get("input").setValue(v);
      await w.get("input").trigger("keydown", { key });
    };
    await edit("结尾", "Escape");
    await edit("  ", "Enter");
    expect(w.emitted("rename")).toBeUndefined();
    await edit(" 高潮 ", "Enter");
    expect(w.emitted("rename")).toEqual([["高潮"]]);
    w.unmount();
  });
});

describe("画布搜索", () => {
  const input = {
    shots: [shot(0, { location: "海边" }, { narration: "Coffee 时间" }), shot(1, { character_stale: true }, { narration: "有 1 杯" }), shot(2, {}, { isReviewing: true })],
    subjects: [{ id: "m_1", kind: "prop", title: "咖啡杯", appearance: "白瓷" } as ProductSubject],
    character: null, groups: [group("开场", 0, 1)],
  };
  const ids = (q: string, f: Parameters<typeof searchCanvas>[2] = null) => searchCanvas(input, q, f).map((h) => h.id);

  it("不分大小写，多个词都要有；素材和分组也能找到", () => {
    expect(ids("coffee 海边")).toEqual(["shot-0"]);
    expect(ids("coffee 白瓷")).toEqual([]);
    expect(ids("白瓷")).toEqual(["subject-m_1"]);
    expect(ids("开场")).toEqual(["section-开场", "shot-0", "shot-1"]);
  });

  it("输镜号时那一镜排第一", () => {
    expect(ids("镜头 3")).toEqual(["shot-2"]);
    expect(ids("1")[0]).toBe("shot-0");
    expect(ids("1")).toContain("shot-1"); // 旁白里有 1
  });

  it("按状态筛", () => {
    expect(ids("", "stale")).toEqual(["shot-1"]);
    expect(ids("", "review")).toEqual(["shot-2"]);
  });

  it("↓ 加回车跳转；拼音没选完时回车不跳；Esc 关闭", async () => {
    const w = mount(CanvasSearch, { props: { input } });
    const box = w.get('[data-testid="cv-search-input"]');
    await box.trigger("keydown", { key: "ArrowDown" });
    await box.trigger("keydown", { key: "Enter", isComposing: true });
    expect(w.emitted("go")).toBeUndefined();
    await box.trigger("keydown", { key: "Enter" });
    expect((w.emitted("go")![0][0] as { id: string }).id).toBe("shot-1");
    await box.trigger("keydown", { key: "Escape" });
    expect(w.emitted("close")).toHaveLength(1);
  });
});

describe("小地图", () => {
  it("装下所有节点，比例不变形", () => {
    const f = mapFrame([{ x: -300, y: 0, w: 100, h: 100 }, { x: 900, y: 2000, w: 100, h: 300 }], 1.5);
    expect(f.w / f.h).toBeCloseTo(1.5);
    expect(f.x).toBeLessThan(-300);
    expect(f.x + f.w).toBeGreaterThan(1000);
    expect(f.y).toBeLessThan(0);
    expect(f.y + f.h).toBeGreaterThan(2300);
  });
});
