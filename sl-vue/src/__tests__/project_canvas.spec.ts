import { setupLocale } from "@/i18n";
import { mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it } from "vitest";
import { buildCanvasGraph, FINAL_ID, loadPositions, savePositions, shotIndexOf } from "@/components/canvas2/canvasGraph";
import TextNode from "@/components/canvas2/TextNode.vue";
import StudioSidePanel from "@/components/studio/StudioSidePanel.vue";
import ShotPanel from "@/components/canvas2/ShotPanel.vue";
import CompareOverlay from "@/components/canvas2/CompareOverlay.vue";
import FramePanel from "@/components/canvas2/FramePanel.vue";
import { latestBatch, toStudioShots } from "@/components/studio/studioTypes";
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

const v = (n: number, batch = "") => ({ n, note: n === 1 ? "初版" : "更近", hints: [], cost_cny: 1.2, created_at: "", batch, url: `/api/v1/web/assets/v${n}` });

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

  it("edits the authored description, discards cancelled changes and permits removing narration", async () => {
    const [finished] = toStudioShots(project([shot(0, {
      status: "locked", editable: false, reshootable: true, script_editable: true,
      scene_summary: "窗边咖啡", kling_prompt: "camera push in", current_version: 1, versions: [v(1)],
    })], { status: "completed", current_review_index: null }));
    const node = mount(TextNode, { props: { data: { kind: "text", shot: finished }, selected: false },
      global: { stubs: { Handle: true } } });
    expect(node.text()).toContain("窗边咖啡");
    expect(node.text()).not.toContain("camera push in");
    const w = mount(ShotPanel, { props: { ...base, shot: finished, versionN: 1 } });
    await w.get("[data-testid=cv-script-edit]").trigger("click");
    const visual = "[data-testid=cv-script-visual]";
    expect((w.get(visual).element as HTMLTextAreaElement).value).toBe("窗边咖啡");
    await w.get(visual).setValue("临时输入");
    await w.findAll("button").find(b => b.text() === "取消")!.trigger("click");
    await w.get("[data-testid=cv-script-edit]").trigger("click");
    await w.get("[data-testid=cv-script-narration]").setValue("");
    await w.get("[data-testid=cv-script-save]").trigger("click");
    expect(w.emitted("edit-script")).toEqual([[{ narration: "" }]]);
  });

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
    expect(w.emitted("regenerate")![0]).toEqual(["人物近一点", 1]);
  });

  it("shoots several takes at once and quotes the price for all of them", async () => {
    const w = mount(ShotPanel, { props: { ...base, shot: reviewing, versionN: 2 } });
    await w.get("[data-testid=cv-note]").setValue("光线暖一点");
    await w.get("[data-testid=cv-candidates]").findAll("button").find((b) => b.text() === "3")!.trigger("click");
    const btn = w.get("[data-testid=cv-regenerate]");
    expect(btn.text()).toBe("重拍 3 版");
    await btn.trigger("click");
    expect(btn.text()).toContain("出 3 版");
    expect(btn.text()).toContain("¥4.50");
    await btn.trigger("click");
    expect(w.emitted("regenerate")![0]).toEqual(["光线暖一点", 3]);
  });

  it("offers side-by-side compare once a shot has several versions", async () => {
    const w = mount(ShotPanel, { props: { ...base, shot: reviewing, versionN: 2 } });
    await w.get("[data-testid=cv-compare-open]").trigger("click");
    expect(w.emitted("compare")).toHaveLength(1);
    const single = mount(ShotPanel, { props: { ...base, shot: pending, versionN: null } });
    expect(single.find("[data-testid=cv-compare-open]").exists()).toBe(false);
  });

  it("offers switching only to a non-current version of the shot under review", async () => {
    const onCurrent = mount(ShotPanel, { props: { ...base, shot: reviewing, versionN: 2 } });
    expect(onCurrent.find("[data-testid=cv-use-version]").exists()).toBe(false);
    const onOld = mount(ShotPanel, { props: { ...base, shot: reviewing, versionN: 1 } });
    await onOld.get("[data-testid=cv-use-version]").trigger("click");
    expect(onOld.emitted("use-version")![0]).toEqual([1]);
    await onOld.get("[data-testid=cv-continue]").trigger("click");
    expect(onOld.emitted("continue")).toHaveLength(1);
    await onOld.setProps({ continueExtra: 2.4 });
    expect(onOld.get("[data-testid=cv-continue]").text()).toContain("追加 ¥2.40 继续");
  });
});

describe("candidate batches", () => {
  const [batched] = toStudioShots(
    project([shot(0, { status: "waiting_review", editable: false, versions: [v(1), v(2, "b1"), v(3, "b1"), v(4, "b1")], current_version: 4 })]),
  );

  it("latestBatch returns the takes of the last multi-candidate run only", () => {
    expect(latestBatch(batched).map((x) => x.n)).toEqual([2, 3, 4]);
    const [single] = toStudioShots(project([shot(0, { versions: [v(1), v(2)], current_version: 2 })]));
    expect(latestBatch(single)).toEqual([]);
  });

  it("captures the video comparison scope without inferring a pick", async () => {
    const s = { ...batched, raw: { ...batched.raw, selection_tracking: true } };
    const w = mount(CompareOverlay, { props: { shot: s, vertical: true, canPick: true, submitting: false } });
    await w.get("[data-testid=cv-compare-all]").trigger("click");
    expect(w.emitted("present")).toEqual([[0,"video",[2,3,4]], [0,"video",[1,2,3,4]]]);
    expect(w.emitted("pick")).toBeUndefined();
    w.unmount();
  });

  it("compares only equal inputs and keeps a retry available in history", async () => {
    const shots = toStudioShots(project([shot(0, {
      take_budget_enabled: true, take_ranking: { recommended: 4, order: [4,2] },
      versions: [v(1), { ...v(2,"b"), comparison_id: "tail" }, { ...v(3,"b"), comparison_id: "fresh", retries: 1 },
        { ...v(4,"b"), comparison_id: "tail" }], current_version: 2,
    })]));
    expect(latestBatch(shots[0]).map(x => x.n)).toEqual([2,4]);
    const w = mount(CompareOverlay, { props: { shot: shots[0], vertical: true, canPick: true, submitting: false } });
    expect(w.text()).toContain("同输入推荐 v4");
    expect(w.find("[data-testid=cv-compare-v3]").exists()).toBe(false);
    await w.get("[data-testid=cv-compare-all]").trigger("click");
    expect(w.text()).not.toContain("同输入推荐");
    expect(w.find("[data-testid=cv-compare-v3]").exists()).toBe(true);
    w.unmount();
  });

  it("compares the latest batch side by side and picks by click or number key", async () => {
    const w = mount(CompareOverlay, { props: { shot: batched, vertical: true, canPick: true, submitting: false }, attachTo: document.body });
    expect(w.findAll("[data-testid^=cv-compare-v]").map((x) => x.attributes("data-testid"))).toEqual(["cv-compare-v2", "cv-compare-v3", "cv-compare-v4"]);
    await w.get("[data-testid=cv-compare-v2] button").trigger("click");
    expect(w.emitted("pick")![0]).toEqual([2]);
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "2" }));
    expect(w.emitted("pick")![1]).toEqual([3]);
    // the current take can't be "picked" again
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "3" }));
    expect(w.emitted("pick")).toHaveLength(2);
    await w.get("[data-testid=cv-compare-all]").trigger("click");
    expect(w.findAll("[data-testid^=cv-compare-v]")).toHaveLength(4);
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    expect(w.emitted("close")).toHaveLength(1);
    w.unmount();
  });

  it("is view-only for a shot that is not under review", async () => {
    const w = mount(CompareOverlay, { props: { shot: batched, vertical: true, canPick: false, submitting: false } });
    await w.get("[data-testid=cv-compare-v2] button").trigger("click");
    expect(w.emitted("pick")).toBeUndefined();
    w.unmount();
  });
});

describe("re-shooting a shot that was already locked", () => {
  const p = project(
    [
      shot(0, { status: "locked", editable: false, reshootable: true, versions: [v(1), v(2)], current_version: 1 }),
      shot(1, { status: "waiting_review", editable: false, versions: [v(1)], current_version: 1, first_frame_source: "chain" }),
    ],
    { current_review_index: 1 },
  );
  const [locked] = toStudioShots(p);
  const base = { durations: [5, 10], charsPerSec: 8.2, submitting: false };

  it("re-shoots with a price check and never offers 'continue'", async () => {
    const w = mount(ShotPanel, { props: { ...base, shot: locked, versionN: 1 } });
    expect(w.find("[data-testid=cv-continue]").exists()).toBe(false);
    await w.get("[data-testid=cv-note]").setValue("人物再近一点");
    await w.get("[data-testid=cv-candidates]").findAll("button").find((b) => b.text() === "2")!.trigger("click");
    const btn = w.get("[data-testid=cv-regenerate]");
    await btn.trigger("click");
    expect(btn.text()).toContain("¥3.00");
    await btn.trigger("click");
    expect(w.emitted("reshoot")![0]).toEqual(["人物再近一点", 2]);
    expect(w.emitted("regenerate")).toBeUndefined();
  });

  it("switches a locked shot to another take and warns about the chained next shot", async () => {
    const w = mount(ShotPanel, { props: { ...base, shot: locked, versionN: 2, nextChained: true, finalMade: true } });
    expect(w.get("[data-testid=cv-reshoot-note]").text()).toContain("按新结尾重拍");
    expect(w.get("[data-testid=cv-reshoot-note]").text()).toContain("重新合成成片");
    await w.get("[data-testid=cv-use-version]").trigger("click");
    expect(w.emitted("use-version")![0]).toEqual([2]);
  });

  it("stays read-only for a locked shot that cannot be re-shot", () => {
    const [plain] = toStudioShots(
      project([shot(0, { status: "locked", editable: false, versions: [v(1), v(2)], current_version: 1 }), shot(1)], { current_review_index: 1 }),
    );
    const w = mount(ShotPanel, { props: { ...base, shot: plain, versionN: 2 } });
    expect(w.find("[data-testid=cv-regenerate]").exists()).toBe(false);
    expect(w.find("[data-testid=cv-use-version]").exists()).toBe(false);
    expect(w.text()).toContain("已通过");
  });
});

describe("next shot no longer lines up after the previous one changed take", () => {
  const p = project(
    [
      shot(0, { status: "locked", editable: false, reshootable: true, versions: [v(1), v(2)], current_version: 2 }),
      shot(1, { status: "locked", editable: false, reshootable: true, versions: [v(1)], current_version: 1, first_frame_source: "chain", chain_stale: true }),
    ],
    { status: "completed", current_review_index: null },
  );
  const shots = toStudioShots(p);
  const base = { durations: [5, 10], charsPerSec: 8.2, submitting: false };

  it("draws the chain edge as broken", () => {
    const { edges } = buildCanvasGraph({ shots, finalUrl: "", aspectRatio: "9:16", positions: {} });
    const chain = edges.find((e) => e.id.startsWith("chain-"))!;
    expect(String(chain.class)).toContain("edge-chain-stale");
    expect(chain.label).toContain("接不上");
  });

  it("re-shoots from the new last frame after a price check, without a note", async () => {
    const w = mount(ShotPanel, { props: { ...base, shot: shots[1], versionN: 1 } });
    expect(w.find("[data-testid=cv-note]").exists()).toBe(true); // a normal re-shoot stays possible
    const btn = w.get("[data-testid=cv-rechain]");
    await btn.trigger("click");
    expect(btn.text()).toContain("¥1.50");
    expect(w.emitted("rechain")).toBeUndefined();
    await btn.trigger("click");
    expect(w.emitted("rechain")![0]).toEqual([1]);
  });

  it("says nothing when the shot still lines up", () => {
    const w = mount(ShotPanel, { props: { ...base, shot: shots[0], versionN: 2 } });
    expect(w.find("[data-testid=cv-chain-stale]").exists()).toBe(false);
  });
});


describe("pick the first frame before shooting the video", () => {
  const opt = (n: number, score: number | null, artifact = false) => ({ n, url: `/api/v1/web/assets/f${n}`, score, artifact, note: "", cost_cny: 0.2 });

  it("shows a frame node for shots that can still pick one, even before any image exists", () => {
    const shots = toStudioShots(
      project([shot(0, { frame_pickable: true }), shot(1, { frame_pickable: true, frame_options: [opt(1, 0.5), opt(2, 0.7)] })], {
        status: "storyboard_ready",
        current_review_index: null,
      }),
    );
    const { nodes, edges } = buildCanvasGraph({ shots, finalUrl: "", aspectRatio: "9:16" });
    const f0 = nodes.find((n) => n.id === "frame-0")!;
    const f1 = nodes.find((n) => n.id === "frame-1")!;
    expect(f0.data).toMatchObject({ url: "", optionCount: 0, picked: 0, pickable: true });
    expect(f1.data).toMatchObject({ optionCount: 2, picked: 0 });
    expect((f1.data as { optionUrls: string[] }).optionUrls).toHaveLength(2);
    expect(edges.some((e) => e.source === "frame-0" && e.target.startsWith("video-0"))).toBe(true);
  });

  it("offers blind review before generating and never leaks the top pick or score", async () => {
    const [s] = toStudioShots(project([shot(0, { frame_pickable: true, selection_tracking: true,
      frame_ranking: { order: [], recommended: null, tied: [] } })]));
    const w = mount(FramePanel, { props: { shot: s, submitting: false, afterFirst: false } });
    await w.get("[data-testid=cv-blind]").setValue(true);
    await w.get("[data-testid=cv-frame-make]").trigger("click");
    await w.get("[data-testid=cv-frame-make]").trigger("click");
    expect(w.emitted("make")![0]).toEqual([1, "", true]);
    await w.setProps({ shot: { ...s, raw: { ...s.raw, frame_blind: true, frame_options: [opt(1,.7), opt(3,.9)],
      frame_ranking: { order: [3, 1], recommended: 3, tied: [] } } } });
    expect(w.emitted("present")).toEqual([[0,"frame",[1,3]]]);
    expect(w.text()).toContain("盲选中");
    expect(w.text()).not.toContain("推荐 #3");
    expect(w.find("[data-testid=cv-frame-sort]").exists()).toBe(false);
    expect(w.find("[data-testid=cv-blind]").exists()).toBe(false);
  });

  it("records the rendered order on resort but not on redundant refresh", async () => {
    const [s] = toStudioShots(project([shot(0, { frame_pickable: true, selection_tracking: true,
      frame_options: [opt(1,.7), opt(3,.9)].map(o => ({...o, candidate_id: String(o.n)})),
      frame_ranking: { order: [3, 1], recommended: 3, tied: [] } })]));
    const w = mount(FramePanel, { props: { shot: s, submitting: false, afterFirst: false } });
    await w.get("[data-testid=cv-frame-sort]").trigger("click");
    await w.setProps({ shot: { ...s, raw: { ...s.raw, frame_pick: 1 } } });
    expect(w.emitted("present")).toEqual([[0,"frame",[1,3]], [0,"frame",[3,1]]]);
  });

  it("quotes the price and asks once before making images", async () => {
    const [s] = toStudioShots(project([shot(0, { frame_pickable: true, frame_unit_cost_cny: 0.2 })], { status: "storyboard_ready" }));
    const w = mount(FramePanel, { props: { shot: s, submitting: false, afterFirst: false } });
    await w.findAll("button").find((b) => b.text() === "2 张")!.trigger("click");
    await w.get("[data-testid=cv-frame-note]").setValue("商品放正中");
    const btn = w.get("[data-testid=cv-frame-make]");
    expect(btn.text()).toContain("¥0.40");
    await btn.trigger("click");
    expect(w.emitted("make")).toBeUndefined();
    await btn.trigger("click");
    expect(w.emitted("make")![0]).toEqual([2, "商品放正中"]);
  });

  it("picks by click, marks the best-scored clean image, and un-picks on a second click", async () => {
    const [s] = toStudioShots(
      project([shot(0, { frame_pickable: true, frame_options: [opt(1, 0.5), opt(2, 0.9, true), opt(3, 0.7)], frame_pick: 1 })]),
    );
    const w = mount(FramePanel, { props: { shot: s, submitting: false, afterFirst: true } });
    expect(w.get("[data-testid=cv-frame-option-3]").text()).toContain("推荐"); // #2 scores higher but has text
    expect(w.get("[data-testid=cv-frame-option-2]").text()).toContain("疑似有字");
    expect(w.text()).toContain("不接上一镜的结尾画面");
    await w.get("[data-testid=cv-frame-option-3]").trigger("click");
    await w.get("[data-testid=cv-frame-option-1]").trigger("click");
    expect(w.emitted("pick")).toEqual([[3], [0]]);
  });

  it("keeps numbers and a frozen display order when delayed scores arrive", async () => {
    const options = [1, 3, 4].map(n => ({
      ...opt(n, null), candidate_id: String(n), stale: n === 4,
      evaluation: {
        status: "eligible" as const, reasons: ["商品逐项达标"], total: 80, product: 80,
        products: [{ title: "杯", id: "p", score: 80 }], match: 80, quality: 80, character: null,
        source: "estimate" as const, model: "test", rule_version: "v1", elapsed_ms: 20,
        estimated_cny: .5, actual_cny: null,
      },
    }));
    const [s] = toStudioShots(project([shot(0, {
      frame_options: options, frame_pickable: true, frame_pick: 1, frame_unit_cost_cny: .2, frame_review_unit_cny: .5,
      frame_ranking: { order: [3, 1], recommended: 3, tied: [] },
      frame_batch: { batch_id: "b", status: "scoring", failed: [2] },
    })]));
    const w = mount(FramePanel, { props: { shot: s, submitting: false, afterFirst: false } });
    expect(w.text()).toContain("未生成图片 · #2");
    expect(w.text()).toContain("首帧评分中");
    expect(w.text()).toContain("暂无可核实账单");
    expect(w.get("[data-testid=cv-frame-option-4]").attributes("disabled")).toBeDefined();
    expect(w.get("[data-testid=cv-frame-make]").text()).toContain("¥0.70");
    await w.get("[data-testid=cv-frame-sort]").trigger("click");
    await w.get("[data-testid=cv-frame-option-1]").trigger("click");
    expect(w.emitted("pick")).toEqual([[0]]);
    await w.setProps({ shot: { ...s, raw: { ...s.raw, frame_ranking: { order: [1, 3], recommended: null, tied: [1, 3] } } } });
    expect(w.get("[data-testid=cv-frame-options] button").attributes("data-testid")).toBe("cv-frame-option-3");
    expect(w.text()).toContain("并列");
    expect(w.text()).not.toContain("推荐 #3");
    expect(w.get("[data-testid=cv-frame-option-1]").attributes("aria-pressed")).toBe("true");
  });

  it("shows the provider's specific reason instead of suggesting a retry", () => {
    const reason = "当前后端只支持文生图，不能使用参考图";
    const [s] = toStudioShots(project([shot(0, {
      frame_batch: { batch_id: "b", status: "failed", failed: [1, 2], spec_error: reason },
    })]));
    const w = mount(FramePanel, { props: { shot: s, submitting: false, afterFirst: false } });
    expect(w.text()).toContain(reason);
    expect(w.text()).not.toContain("稍后重试");
    expect(w.text()).toContain("未生成图片 · #1、#2");
  });

  it("never promotes a legacy score over an inconclusive batch", () => {
    const [s] = toStudioShots(project([shot(0, {
      frame_options: [opt(1, .95), { ...opt(2, null), candidate_id: "c2" }],
      frame_ranking: { order: [], recommended: null, tied: [] },
      frame_batch: { batch_id: "b", status: "failed", failed: [3] },
    })]));
    const w = mount(FramePanel, { props: { shot: s, submitting: false, afterFirst: false } });
    expect(w.text()).toContain("暂无可推荐图片");
    expect(w.text()).toContain("本批生成失败");
    expect(w.text()).not.toContain("旧版推荐");
  });

  it("is view-only once the shot has passed", () => {
    const [s] = toStudioShots(project([shot(0, { status: "locked", frame_pickable: false, frame_options: [opt(1, 0.5)], frame_pick: 1 })]));
    const w = mount(FramePanel, { props: { shot: s, submitting: false, afterFirst: false } });
    expect(w.find("[data-testid=cv-frame-make]").exists()).toBe(false);
    expect((w.get("[data-testid=cv-frame-option-1]").element as HTMLButtonElement).disabled).toBe(true);
  });
});

describe("per-shot camera settings", () => {
  const paramOptions = {
    size: [{ value: "close", label: "近景" }, { value: "detail", label: "特写" }],
    angle: [{ value: "top", label: "顶拍平铺" }],
    move: [{ value: "push_in", label: "推近" }],
  };
  const base = { durations: [5, 10], charsPerSec: 8.2, submitting: false, versionN: null, shotParamOptions: paramOptions };

  it("saves shot size and camera move with the shot, and only sends them when changed", async () => {
    const [s] = toStudioShots(project([shot(0)], { status: "storyboard_ready", current_review_index: null }));
    const w = mount(ShotPanel, { props: { ...base, shot: s } });
    await w.get("[data-testid=cv-param-size]").setValue("detail");
    await w.get("[data-testid=cv-param-move]").setValue("push_in");
    await w.get("[data-testid=cv-save]").trigger("click");
    expect(w.emitted("save")![0][0]).toEqual({
      narration: "旁白0",
      visual_prompt: "视频0",
      duration_sec: 5,
      shot_params: { size: "detail", move: "push_in" },
    });
  });

  it("shows the saved settings and hides them for shots already shot", () => {
    const [s] = toStudioShots(project([shot(0, { shot_params: { size: "close" } })], { status: "storyboard_ready", current_review_index: null }));
    const w = mount(ShotPanel, { props: { ...base, shot: s } });
    expect((w.get("[data-testid=cv-param-size]").element as HTMLSelectElement).value).toBe("close");
    const [r] = toStudioShots(project([shot(0, { status: "waiting_review", editable: false })]));
    expect(mount(ShotPanel, { props: { ...base, shot: r } }).find("[data-testid=cv-shot-params]").exists()).toBe(false);
  });
});

it("localizes edge descriptions and omits unavailable reference counts on imported shots", async ({ onTestFinished }) => {
  onTestFinished(() => setupLocale("zh"));
  await setupLocale("ru");
  const versions = [{ ...v(1), inputs: { first_frame: "picked:#1", duration_sec: 80 / 30, model: "本地剪辑" } }];
  const shots = toStudioShots(project([shot(7, { current_version: 1, versions, first_frame_url: "/preview" })]));
  const { edges } = buildCanvasGraph({ shots, finalUrl: "", aspectRatio: "9:16" });
  expect(edges.find(e => e.source === "text-7")?.ariaLabel).toContain("Кадр 8 · начальное изображение");
  const w = mount(ShotPanel, { props: { durations: [5], charsPerSec: 8, submitting: false, shot: shots[0], versionN: 1 } });
  const text = w.get("[data-testid=cv-inputs]").text();
  expect(text).toContain("Локальный монтаж · 2.67 с");
  expect(text).toContain("Выбран №1");
  expect(text).not.toMatch(/undefined|Референсы/);
});

it("translates report values from the production renderer", async ({ onTestFinished }) => {
  onTestFinished(() => setupLocale("zh"));
  await setupLocale("ru");
  const p = project([], { final_video: {
    video_id: "V", asset_id: "", url: "", download_url: "", cover_asset_id: "", cover_url: "",
    title: "", tags: [], quality_score: null, final_score: null, pending_score: false,
    quality_report: {
      warnings: [{ code: "SFX", message: "音效分析失败，已跳过音效" }], warning_count: 1,
      metrics: { caption_source: "whisper_timestamps", transition_type: "fade (0.30s)", bgm_mood: "轻松/日常",
        hard_cuts_on_chained_shots: 2, native_ambience: "保留 2 段模型原生环境声" },
    },
  } });
  const w = mount(StudioSidePanel, { props: { project: p, shots: [], selected: "final", previewVersion: {}, submitting: false } });
  await w.findAll("button")[2].trigger("click");
  const report = w.get("[data-testid=studio-report]").text();
  expect(report).toContain("Наплыв · 0.30 с");
  expect(report).toContain("Непринуждённая");
  expect(report).not.toMatch(/[一-龥]|whisper_timestamps|hard_cuts_on_chained_shots/);
});
