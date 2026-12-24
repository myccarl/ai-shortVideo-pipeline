import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("@/api/client", () => ({ default: { get, post } }));

import ComposeStudio from "@/components/canvas2/ComposeStudio.vue";
import FramePanel from "@/components/canvas2/FramePanel.vue";
import type { StudioShot } from "@/components/studio/studioTypes";
import { useWebProjectStore } from "@/stores/webProjectStore";
import type { ProductSubject, WebFrameOption, WebProjectDetail, WebShot } from "@/types/web";

const frame = (n: number, extra: Partial<WebFrameOption> = {}): WebFrameOption =>
  ({ n, url: `/f${n}.png`, score: null, artifact: false, note: "", cost_cny: 0, ...extra });
const shot = (index: number, raw: Partial<WebShot> = {}): StudioShot => ({
  raw: { index, subject_refs: ["p1"], frame_options: [], frame_pickable: true, ...raw }, index, no: index + 1, versions: [], isReviewing: false,
} as unknown as StudioShot);
const subject = (id: string, kind: ProductSubject["kind"]): ProductSubject =>
  ({ id, kind, title: id, appearance: "", version: "1", latest_version: "1", stale: false });
const lead = { key: "k", title: "小林", description: "", one_off: false, has_image: true, version: "1", latest_version: "1", stale: false };
const open = (first: StudioShot, extra: Record<string, unknown> = {}) => mount(ComposeStudio, {
  props: {
    projectId: "p", shot: first, shots: [first, shot(1, { frame_options: [frame(3)] })], character: lead,
    subjects: [subject("p1", "product"), subject("m_1", "place")], offer: { max_refs: 3, cost_cny: 0.4 },
    vertical: true, submitting: false, ...extra,
  },
});

beforeEach(() => {
  setActivePinia(createPinia());
  get.mockReset();
  post.mockReset();
});

describe("多图合成", () => {
  it("starts with the lead and the shot's product, and pays only after confirming", async () => {
    const w = open(shot(0));
    expect(w.findAll("[data-testid=cv-compose-pieces] figure")).toHaveLength(2);
    await w.get("[data-testid='cv-compose-pick-f:1:3']").trigger("click"); // 别的镜头的首帧也能用
    expect(w.get("[data-testid='cv-compose-pick-s:m_1']").attributes("disabled")).toBeDefined(); // 满了
    await w.get("[data-testid=cv-compose-note]").setValue(" 图1 拿着图2 ");
    const button = w.get("[data-testid=cv-compose-make]");
    expect(button.text()).toContain("¥0.40");
    await button.trigger("click");
    expect(w.emitted("compose")).toBeUndefined();
    await button.trigger("click");
    expect(w.emitted("compose")).toEqual([[0, [{ type: "character" }, { type: "subject", id: "p1" }, { type: "frame", shot: 1, n: 3 }], "图1 拿着图2"]]);
  });

  it("asks again after the choice changes, and needs two pictures", async () => {
    const w = open(shot(0));
    const button = w.get("[data-testid=cv-compose-make]");
    await button.trigger("click");
    await w.get("[data-testid='cv-compose-pick-s:m_1']").trigger("click");
    expect(button.text()).toContain("合成一张");
    await w.get("[data-testid='cv-compose-pick-s:m_1']").trigger("click");
    await w.get("[data-testid=cv-compose-pick-lead]").trigger("click");
    expect(button.attributes("disabled")).toBeDefined();
  });

  it("shows the new picture, then uses it or keeps it as an asset", async () => {
    const w = open(shot(0));
    const made = frame(1, { origin: { type: "compose", refs: [{ type: "character" }, { type: "subject", id: "p1" }] } });
    await w.setProps({ shot: shot(0, { frame_options: [made] }) });
    expect(w.get("[data-testid=cv-compose-result]").attributes("src")).toContain("/f1.png");
    const store = useWebProjectStore();
    store.currentProject = { id: "p", shots: [] } as unknown as WebProjectDetail;
    post.mockResolvedValue({ data: { on_canvas: true, project: { id: "p", shots: [] } } });
    await w.get("[data-testid=cv-keep-open]").trigger("click");
    await w.get("[data-testid=cv-keep-title]").setValue("窗边");
    await w.get("form").trigger("submit");
    await flushPromises();
    expect(post).toHaveBeenCalledWith("/api/v1/web/projects/p/clips/0/frames/1/material", { kind: "place", title: "窗边" });
    expect(w.get("[role=status]").text()).toContain("放上画布");
    await w.get("[data-testid=cv-compose-use]").trigger("click");
    expect(w.emitted("use")).toEqual([[0, 1]]);
  });

  it("sends the price that was shown", async () => {
    const store = useWebProjectStore();
    store.currentProject = { id: "p", shots: [], frame_compose: { max_refs: 10, cost_cny: 0.4 } } as unknown as WebProjectDetail;
    post.mockResolvedValue({ data: { status: "generating" } });
    expect(await store.composeFrame(2, [{ type: "character" }], "")).toBe(true);
    expect(post).toHaveBeenCalledWith("/api/v1/web/projects/p/clips/2/frames/compose", { refs: [{ type: "character" }], note: "", estimated_cost_cny: 0.4 });
    expect(store.currentProject?.status).toBe("generating");
  });

  it("is offered only when the image model supports it", async () => {
    const w = mount(FramePanel, { props: { shot: shot(0), submitting: false, afterFirst: false } });
    expect(w.find("[data-testid=cv-frame-compose]").exists()).toBe(false);
    await w.setProps({ canCompose: true });
    await w.get("[data-testid=cv-frame-compose]").trigger("click");
    expect(w.emitted("compose")).toHaveLength(1);
  });
});
