import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("@/api/client", () => ({ default: { get, post } }));

import FrameNode from "@/components/canvas2/FrameNode.vue";
import FramePanel from "@/components/canvas2/FramePanel.vue";
import FrameStudio from "@/components/canvas2/FrameStudio.vue";
import ShotPanel from "@/components/canvas2/ShotPanel.vue";
import type { StudioShot } from "@/components/studio/studioTypes";
import { useWebProjectStore } from "@/stores/webProjectStore";
import type { WebFrameOption, WebProjectDetail, WebShot } from "@/types/web";

const still: WebFrameOption = {
  n: 5, url: "/still.png", score: null, artifact: false, note: "", cost_cny: 0,
  origin: { type: "grab", shot: 0, version: 2, time: 1.25 },
};
const edited: WebFrameOption = { ...still, n: 6, url: "/edited.png", note: "杯子换成白色", origin: { type: "edit", from: 5 } };

function shot(index: number, extra: Partial<WebShot> = {}, versions = 2): StudioShot {
  const raw = {
    index, clip_no: index + 1, clip_id: "c" + index, narration_segment: "旁白", narration_limit: 40,
    scene_summary: "桌面", image_prompt: "桌面", kling_prompt: "桌面", duration_sec: 5, status: "locked",
    regen_count: 0, dirty_reason: "", editable: false, reshootable: true, preview_asset_id: "", preview_url: "",
    estimated_cost_cny: 1.5, frame_unit_cost_cny: 0.2, frame_editable: true, frame_options: [], ...extra,
  } as WebShot;
  return {
    raw, index, no: index + 1, status: raw.status, duration: 5, narration: "旁白", scene: "桌面",
    versions: Array.from({ length: versions }, (_, i) => ({ n: i + 1, url: `/v${i + 1}.mp4`, note: "", costCny: 1.5, batch: "" })),
    currentVersion: 1, thumbUrl: "", isReviewing: false,
  } as unknown as StudioShot;
}
const studio = (shots: StudioShot[], extra: Record<string, unknown> = {}) =>
  mount(FrameStudio, { props: { shot: shots[0], shots, versionN: 2, vertical: true, submitting: false, ...extra } });

beforeEach(() => {
  setActivePinia(createPinia());
  get.mockReset();
  post.mockReset();
});

describe("定格", () => {
  it("keeps the frame under the playhead of the take being viewed", async () => {
    const w = studio([shot(0), shot(1), shot(2)]);
    const video = w.get("[data-testid=cv-studio-video]");
    expect(video.attributes("src")).toBe("/v2.mp4");
    Object.defineProperty(video.element, "duration", { value: 5 });
    await video.trigger("loadedmetadata");
    const scrub = w.get("[data-testid=cv-studio-scrub]");
    (scrub.element as HTMLInputElement).value = "1.25";
    await scrub.trigger("input");
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight" }));
    expect(w.findAll("[data-testid^=cv-studio-target-]")).toHaveLength(2); // this shot or the next one
    await w.get("[data-testid=cv-studio-target-1]").trigger("click");
    await w.get("[data-testid=cv-studio-grab]").trigger("click");
    const [target, payload] = w.emitted("grab")![0] as [number, { shot: number; version: number; time_sec: number }];
    expect([target, payload.shot, payload.version]).toEqual([1, 0, 2]);
    expect(payload.time_sec).toBeCloseTo(1.25 + 1 / 24, 2);
  });

  it("puts a new still on the table, quotes the edit once, and compares with the original", async () => {
    const w = studio([shot(0)]);
    const withStill = shot(0, { frame_options: [still] });
    await w.setProps({ shot: withStill, shots: [withStill] });
    expect(w.get("[data-testid=cv-studio-frame]").attributes("src")).toContain("/still.png");
    expect(w.text()).toContain("镜头 1 · v2 · 1.25 秒");
    expect(w.find("[data-testid=cv-studio-source]").exists()).toBe(false);

    const button = w.get("[data-testid=cv-studio-edit]");
    expect(button.attributes("disabled")).toBeDefined();
    await w.get("[data-testid=cv-studio-note]").setValue("杯子换成白色");
    await button.trigger("click");
    expect(button.text()).toContain("¥0.20");
    expect(w.emitted("edit")).toBeUndefined();
    await w.get("[data-testid=cv-studio-note]").setValue("杯子换成黑色"); // a changed request is confirmed again
    await button.trigger("click");
    expect(w.emitted("edit")).toBeUndefined();
    await button.trigger("click");
    expect(w.emitted("edit")).toEqual([[0, 5, "杯子换成黑色"]]);

    const done = shot(0, { frame_options: [still, edited] });
    await w.setProps({ shot: done, shots: [done] });
    expect(w.get("[data-testid=cv-studio-frame]").attributes("src")).toContain("/edited.png");
    await w.get("[data-testid=cv-studio-source]").trigger("click");
    expect(w.get("[data-testid=cv-studio-frame]").attributes("src")).toContain("/still.png");
    await w.get("[data-testid=cv-studio-use]").trigger("click");
    expect(w.emitted("use")).toEqual([[0, 6]]);
  });

  it("offers no paid edit when the image model would ignore the source", () => {
    const s = shot(0, { frame_options: [still], frame_editable: false });
    const w = studio([s], { frameN: 5 });
    expect(w.find("[data-testid=cv-studio-edit]").exists()).toBe(false);
    expect(w.find("[data-testid=cv-studio-use]").exists()).toBe(true);
  });
});

describe("用挑好的首帧重拍", () => {
  const panel = (s: StudioShot) => mount(ShotPanel, {
    props: { shot: s, versionN: 1, durations: [5], charsPerSec: 8, submitting: false, canGrab: true },
  });

  it("starts the reshoot from the chosen image, with one confirmation", async () => {
    const w = panel(shot(0, { frame_options: [still], frame_pick: 5, frame_pick_next: true }));
    await w.get("[data-testid=cv-grab]").trigger("click");
    expect(w.emitted("grab")).toEqual([[1]]);
    const go = w.get("[data-testid=cv-shoot-frame]");
    await go.trigger("click");
    expect(go.text()).toContain("¥1.50");
    expect(w.emitted("reshoot")).toBeUndefined();
    await go.trigger("click");
    expect(w.emitted("reshoot")).toEqual([["从选定的首帧重拍", 1]]);
    await w.get("[data-testid=cv-unpick]").trigger("click");
    expect(w.emitted("unpick")).toHaveLength(1);
  });

  it("stays quiet once the take in use was made from it", () => {
    const w = panel(shot(0, { frame_options: [still], frame_pick: 5, frame_pick_next: false }));
    expect(w.find("[data-testid=cv-next-frame]").exists()).toBe(false);
  });

  it("lets an approved shot choose an image, and says so on the node", async () => {
    const s = shot(0, { frame_options: [still, edited], frame_pick: 5, frame_pick_next: true });
    const w = mount(FramePanel, { props: { shot: s, submitting: false, afterFirst: false } });
    await w.get("[data-testid=cv-frame-option-6]").trigger("click");
    await w.get("[data-testid=cv-frame-edit-6]").trigger("click");
    await w.get("[data-testid=cv-frame-shoot]").trigger("click");
    expect([w.emitted("pick"), w.emitted("edit"), w.emitted("shoot")]).toEqual([[[6]], [[6]], [[]]]);
    expect(w.find("[data-testid=cv-frame-make]").exists()).toBe(false);
    const node = mount(FrameNode, {
      props: { data: { kind: "frame", shot: s, url: "", optionCount: 2, optionUrls: [], picked: 5, pickable: false } },
      global: { stubs: { Handle: true } },
    });
    expect(node.get("[data-testid=cv-frame-next-0]").text()).toContain("#5");
  });
});

describe("store", () => {
  const project = (id = "P1"): WebProjectDetail => ({ id, status: "completed", shots: [shot(0).raw] } as unknown as WebProjectDetail);

  it("shows the still straight away and quotes the known price for an edit", async () => {
    const store = useWebProjectStore();
    store.currentProject = project();
    post.mockResolvedValueOnce({ data: { n: 5, project: { ...project(), title: "新" } } });
    expect(await store.grabFrame(0, { shot: 0, version: 1, time_sec: 1 })).toBe(5);
    expect(store.currentProject.title).toBe("新");
    post.mockResolvedValueOnce({ data: { status: "generating" } });
    expect(await store.editFrame(0, 5, "白色")).toBe(true);
    expect(post.mock.calls[1]).toEqual(["/api/v1/web/projects/P1/clips/0/frames/5/edit", { note: "白色", estimated_cost_cny: 0.2 }]);
    expect(store.currentProject.status).toBe("generating");
  });

  it("ignores a still that arrives after switching projects", async () => {
    const store = useWebProjectStore();
    store.currentProject = project();
    let finish!: (v: unknown) => void;
    post.mockReturnValueOnce(new Promise((r) => { finish = r; }));
    const pending = store.grabFrame(0, { shot: 0, version: 1, time_sec: 1 });
    store.currentProject = project("P2");
    finish({ data: { n: 5, project: project() } });
    await flushPromises();
    expect(await pending).toBeNull();
    expect(store.currentProject.id).toBe("P2");
  });
});
