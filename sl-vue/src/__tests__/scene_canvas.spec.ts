import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import SceneBoard from "@/components/canvas2/SceneBoard.vue";
import { acceptEvent, issues, layoutKey, type Snapshot } from "@/components/canvas2/sceneStudio";
import { savePositions, loadPositions } from "@/components/canvas2/canvasGraph";

const shot = {
  clip_no: 1,
  seconds: 4,
  visual: "杯身",
  narration: "介绍",
  selected: "1",
  refs: [],
  source: {},
  frames: {},
  takes: { "1": { media: { asset_id: "file" } } },
};
const doc: Snapshot = {
  branch_id: "A",
  revision: 3,
  can_undo: true,
  busy: false,
  archived: false,
  subjects: {},
  latest: {},
  shots: { a: shot, b: { ...shot, clip_no: 2, visual: "注水" } },
  prices: { S: { per_shot: 5.34, whole_scene: 5.09 } },
  scenes: [{ id: "S", name: "开场", members: ["a", "b"] }],
  planned: { "shot:b": ["script"] },
  unavailable_assets: [],
  errors: [],
  cut_ready: false,
};
const panel = (locked = false) =>
  mount(SceneBoard, { props: { doc, locked, demo: false, products: [], pid: "p" } });
describe("创作画布", () => {
  it("shows ordered members, duration, stale reasons and prices", () => {
    const w = panel();
    expect(w.text().indexOf("杯身")).toBeLessThan(w.text().indexOf("注水"));
    for (const label of ["8 秒", "画面变化", "逐镜", "5.34", "5.09"]) expect(w.text()).toContain(label);
    expect(issues({ ...doc, errors: [{ scene_id: "S", code: "missing_video" }] }, doc.scenes[0])).toContain(
      "视频不可用",
    );
    w.unmount();
  });
  it("routes dragging and two taps through the same command without directly saving", async () => {
    const w = panel();
    const origin = w.get('[data-port="taila"]'),
      target = w.get('[data-port="targetb"]');
    await origin.trigger("click");
    expect(w.text()).toContain("取消连线");
    await target.trigger("click");
    await origin.trigger("dragstart");
    await target.trigger("drop");
    const calls = w.emitted("connect")!;
    expect(calls).toHaveLength(2);
    expect(calls[0]).toEqual(calls[1]);
    expect(calls[0][1]).toBe("b");
    w.unmount();
  });
  it("disables destructive operations while a job is pending", async () => {
    const w = panel(true);
    await w.get('[data-port="taila"]').trigger("dragstart");
    await w.get('[data-port="targetb"]').trigger("drop");
    expect(w.emitted("connect")).toBeUndefined();
    expect(w.find(".plus").exists()).toBe(false);
    w.unmount();
  });
  it("isolates layouts from each other and from ordinary mode", () => {
    const k = layoutKey("p", "A");
    savePositions(k, { S: { x: 12, y: 7 } });
    expect(loadPositions(k).S.x).toBe(12);
    expect(loadPositions(layoutKey("p", "B"))).toEqual({});
    expect(loadPositions("p")).toEqual({});
  });
  it("ignores stale or foreign event sequences", () => {
    const seen = new Map<string, number>();
    const ev = (branch_id: string, revision: number, sequence: number, project_id = "p") =>
      acceptEvent(
        {
          id: 1,
          type: "scene_order",
          project_id,
          created_at: "",
          payload: { branch_id, revision, sequence, task_id: "t" },
        },
        "p",
        doc,
        seen,
      );
    expect(ev("A", 3, 2)).toBe(true);
    for (const ok of [ev("A", 3, 2), ev("A", 3, 1), ev("B", 3, 4), ev("A", 2, 4), ev("A", 3, 4, "x")])
      expect(ok).toBe(false);
    expect(ev("A", 3, 3)).toBe(true);
  });
});
