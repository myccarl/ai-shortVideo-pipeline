import { mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it } from "vitest";
import { buildCanvasGraph, FINAL_ID, loadPositions, savePositions, shotIndexOf } from "@/components/canvas2/canvasGraph";
import ShotPanel from "@/components/canvas2/ShotPanel.vue";
import { toStudioShots } from "@/components/studio/studioTypes";
import type { WebProjectDetail, WebShot } from "@/types/web";

function shot(index: number, extra: Partial<WebShot> = {}): WebShot {
  return {
    index,
    clip_no: index + 1,
    clip_id: `c${index}`,
    narration_segment: `旁白${index}`,
    narration_limit: 40,
    scene_summary: "",
    image_prompt: `图${index}`,
    kling_prompt: `视频${index}`,
    duration_sec: 5,
    status: "pending",
    regen_count: 0,
    dirty_reason: "",
    editable: true,
    preview_asset_id: "",
    preview_url: "",
    estimated_cost_cny: 1.5,
    ...extra,
  };
}

function project(shots: WebShot[], extra: Partial<WebProjectDetail> = {}): WebProjectDetail {
  return {
    id: "P1",
    title: "t",
    theme: "",
    mode: "vertical",
    status: "reviewing",
    conversation_id: "web:P1",
    storyboard_id: "SB1",
    last_video_id: null,
    cover_asset_id: "",
    cover_url: "",
    error: "",
    created_at: "",
    updated_at: "",
    preferences: { style_name: "", character_key: "", skill_id: "" },
    plans: [],
    selected_choice: 1,
    shots,
    current_review_index: 0,
    final_video: null,
    cost: { estimated_total_cny: 3, spent_cny: 0 },
    events: [],
    ...extra,
  };
}

const v = (n: number) => ({ n, note: n === 1 ? "初版" : "更近", hints: [], cost_cny: 1.2, created_at: "", url: `/api/v1/web/assets/v${n}` });

describe("buildCanvasGraph", () => {
  const shots = toStudioShots(
    project([
      shot(0, { status: "waiting_review", editable: false, versions: [v(1), v(2)], current_version: 2, first_frame_url: "/api/v1/web/assets/f0", first_frame_source: "fresh" }),
      shot(1, { first_frame_source: "chain" }),
    ]),
  );

  it("lays out text → frame → one node per version, plus a final node", () => {
    const { nodes, edges } = buildCanvasGraph({ shots, finalUrl: "", aspectRatio: "9:16" });
    const ids = nodes.map((n) => n.id);
    expect(ids).toEqual(["text-0", "frame-0", "video-0-1", "video-0-2", "text-1", "video-1-pending", FINAL_ID]);
    // the frame fans out to every version
    expect(edges.filter((e) => e.source === "frame-0").map((e) => e.target)).toEqual(["video-0-1", "video-0-2"]);
    // shot 1 has no frame: text links straight to its placeholder
    expect(edges.some((e) => e.source === "text-1" && e.target === "video-1-pending")).toBe(true);
    // only the current version is highlighted and feeds the final video
    expect(edges.find((e) => e.target === "video-0-2")?.class).toBe("edge-current");
    expect(edges.some((e) => e.source === "video-0-2" && e.target === FINAL_ID)).toBe(true);
    expect(edges.some((e) => e.source === "video-0-1" && e.target === FINAL_ID)).toBe(false);
    // chained first frame draws a link from the previous shot's current version
    expect(edges.some((e) => e.id.startsWith("chain-") && e.source === "video-0-2" && e.target === "video-1-pending")).toBe(true);
  });

  it("puts each shot on its own row and honours saved positions", () => {
    const { nodes } = buildCanvasGraph({ shots, finalUrl: "", aspectRatio: "9:16", positions: { "text-1": { x: 5, y: 7 } } });
    const y = (id: string) => nodes.find((n) => n.id === id)!.position.y;
    expect(y("video-0-2")).toBe(y("text-0"));
    expect(nodes.find((n) => n.id === "text-1")!.position).toEqual({ x: 5, y: 7 });
  });

  it("maps node ids back to shot indexes", () => {
    expect(shotIndexOf("video-12-3")).toBe(12);
    expect(shotIndexOf("frame-2")).toBe(2);
    expect(shotIndexOf(FINAL_ID)).toBeNull();
  });
});

describe("canvas layout storage", () => {
  beforeEach(() => localStorage.clear());
  it("round-trips positions per project", () => {
    savePositions("P1", { "text-0": { x: 1, y: 2 } });
    expect(loadPositions("P1")).toEqual({ "text-0": { x: 1, y: 2 } });
    expect(loadPositions("P2")).toEqual({});
  });
});

describe("ShotPanel", () => {
  const [reviewing] = toStudioShots(project([shot(0, { status: "waiting_review", editable: false, versions: [v(1), v(2)], current_version: 2 })]));
  const [pending] = toStudioShots(project([shot(0)], { status: "storyboard_ready", current_review_index: null }));
  const base = { durations: [5, 10], charsPerSec: 8.2, submitting: false };

  it("edits a not-yet-generated shot for free", async () => {
    const w = mount(ShotPanel, { props: { ...base, shot: pending, versionN: null } });
    await w.get("[data-testid=cv-visual]").setValue("深夜书桌");
    await w.findAll("button").find((b) => b.text() === "暖色调")!.trigger("click");
    await w.get("[data-testid=cv-save]").trigger("click");
    expect(w.emitted("save")![0][0]).toEqual({ narration: "旁白0", visual_prompt: "深夜书桌，暖色调", duration_sec: 5 });
    expect(w.find("[data-testid=cv-regenerate]").exists()).toBe(false);
  });

  it("asks for confirmation with the price before re-shooting", async () => {
    const w = mount(ShotPanel, { props: { ...base, shot: reviewing, versionN: 2 } });
    await w.findAll("button").find((b) => b.text() === "人物近一点")!.trigger("click");
    const btn = w.get("[data-testid=cv-regenerate]");
    await btn.trigger("click");
    expect(w.emitted("regenerate")).toBeUndefined();
    expect(btn.text()).toContain("¥1.50");
    await btn.trigger("click");
    expect(w.emitted("regenerate")![0]).toEqual(["人物近一点"]);
  });

  it("offers switching only to a non-current version of the shot under review", async () => {
    const onCurrent = mount(ShotPanel, { props: { ...base, shot: reviewing, versionN: 2 } });
    expect(onCurrent.find("[data-testid=cv-use-version]").exists()).toBe(false);
    const onOld = mount(ShotPanel, { props: { ...base, shot: reviewing, versionN: 1 } });
    await onOld.get("[data-testid=cv-use-version]").trigger("click");
    expect(onOld.emitted("use-version")![0]).toEqual([1]);
    await onOld.get("[data-testid=cv-continue]").trigger("click");
    expect(onOld.emitted("continue")).toHaveLength(1);
  });
});
