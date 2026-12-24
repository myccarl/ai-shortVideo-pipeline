import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { get, put, patch, post, del } = vi.hoisted(() => ({
  get: vi.fn(), put: vi.fn(), patch: vi.fn(), post: vi.fn(), del: vi.fn(),
}));
vi.mock("@/api/client", () => ({ default: { get, put, patch, post, delete: del } }));

import { productImageUrl } from "@/api/webApi";
import { buildCanvasGraph } from "@/components/canvas2/canvasGraph";
import MaterialNode from "@/components/canvas2/MaterialNode.vue";
import MaterialPanel from "@/components/canvas2/MaterialPanel.vue";
import ShotPanel from "@/components/canvas2/ShotPanel.vue";
import type { StudioShot } from "@/components/studio/studioTypes";
import { useWebProjectStore } from "@/stores/webProjectStore";
import type { ProductSubject, WebProjectDetail, WebShot } from "@/types/web";

const item = (kind: ProductSubject["kind"], id: string, patchWith: Partial<ProductSubject> = {}): ProductSubject => ({
  kind, id, title: id, appearance: "", version: "1", latest_version: "1", stale: false, ...patchWith,
});
const place = item("place", "m_1", { title: "海边露台" });
const prop = item("prop", "m_2", { title: "藤编篮" });
const goods = item("product", "p_1", { title: "杯" });

function shot(index: number, extra: Partial<WebShot> = {}): StudioShot {
  const raw = {
    index, clip_no: index + 1, clip_id: "c" + index, narration_segment: "旁白", narration_limit: 40,
    scene_summary: "桌面", image_prompt: "桌面", kling_prompt: "桌面", duration_sec: 5, status: "locked",
    regen_count: 0, dirty_reason: "", editable: false, reshootable: true, preview_asset_id: "", preview_url: "",
    estimated_cost_cny: 1.5, ...extra,
  } as WebShot;
  return {
    raw, index, no: index + 1, status: raw.status, duration: 5, narration: "旁白", scene: "桌面",
    versions: [], currentVersion: 1, thumbUrl: "", isReviewing: false,
  };
}
const shots = [shot(0, { subject_refs: ["p_1", "m_1"], subject_stale: ["m_1"] }), shot(1, { subject_refs: ["m_1", "m_2"] })];

beforeEach(() => {
  setActivePinia(createPinia());
  for (const f of [get, put, patch, post, del]) f.mockReset();
  get.mockResolvedValue({ data: { materials: [] } });
  globalThis.URL.createObjectURL = vi.fn(() => "blob:x");
  globalThis.URL.revokeObjectURL = vi.fn();
});

describe("场景和道具在画布上", () => {
  it("lines up under the products and links the shots that use them", () => {
    const { nodes, edges } = buildCanvasGraph({ shots, subjects: [prop, place, goods], finalUrl: "", aspectRatio: "9:16" });
    const column = nodes.filter((n) => ["subject", "material"].includes(String(n.type)));
    expect(column.map((n) => n.id)).toEqual(["subject-p_1", "subject-m_1", "subject-m_2"]);
    expect(column.map((n) => n.position.y)).toEqual([0, 246, 452]);
    const links = edges.filter((e) => e.source === "subject-m_1");
    expect(links.map((e) => [e.target, e.class, e.label])).toEqual([
      ["text-0", "edge-material edge-material-stale edge-asset-stale", "待更新"], ["text-1", "edge-material", undefined],
    ]);
  });

  it("labels an outdated shot once however many of its places and props changed", () => {
    const both = [shot(0, { subject_refs: ["m_1", "m_2"], subject_stale: ["m_1", "m_2"] })];
    const { edges } = buildCanvasGraph({ shots: both, subjects: [place, prop], finalUrl: "", aspectRatio: "9:16" });
    expect(edges.filter((e) => e.type === "subject").map((e) => e.label)).toEqual(["待更新", undefined]);
  });

  it("keeps many asset lines inside the gap beside the shots", () => {
    const many = Array.from({ length: 9 }, (_, i) => item("prop", `m_${i}`));
    const all = [shot(0, { subject_refs: many.map((m) => m.id) })];
    const lanes = buildCanvasGraph({ shots: all, subjects: many, finalUrl: "", aspectRatio: "9:16" })
      .edges.filter((e) => e.type === "subject").map((e) => e.data.lane as number);
    expect(new Set(lanes).size).toBe(9);
    expect(Math.max(...lanes)).toBe(3);
  });

  it("shows a place as a picture and a prop as a label", () => {
    const node = (subject: ProductSubject) => mount(MaterialNode, {
      props: { data: { kind: "subject", subject, count: 2 } }, global: { stubs: { Handle: true } },
    });
    expect(node(place).text()).toContain("场景 · 2 个镜头");
    expect(node({ ...prop, stale: true }).text()).toContain("道具有更新");
    expect(productImageUrl("m_1", "1")).toContain("/api/v1/web/materials/m_1/images/0");
    expect(productImageUrl("p_1", "1")).toContain("/api/v1/web/ecom/products/p_1/images/0");
  });
});

describe("素材面板", () => {
  const panel = (material: ProductSubject | null, usedIds: string[] = []) =>
    mount(MaterialPanel, { props: { material, usedIds, shots, submitting: false } });

  it("sends only what changed", async () => {
    const w = panel(prop);
    const save = w.get("[data-testid=cv-material-save]");
    expect(save.attributes("disabled")).toBeDefined();
    await w.get("[data-testid=cv-material-shot-0]").trigger("click");
    await save.trigger("click");
    expect(w.emitted("save")![0][0]).toEqual({ id: "m_2", kind: "prop", text: undefined, files: [], shots: [0, 1] });
    // a background reload of the same data keeps the draft
    await w.setProps({ shots: [...shots], material: { ...prop } });
    expect(w.get("[data-testid=cv-material-shot-0]").attributes("aria-pressed")).toBe("true");
  });

  it("needs a name and an image for a new one, and offers saved ones of the same kind", async () => {
    get.mockResolvedValue({ data: { materials: [
      { id: "m_8", kind: "place", title: "厨房", appearance: "", image_count: 1, updated_at: "1" },
      { id: "m_9", kind: "prop", title: "花瓶", appearance: "", image_count: 1, updated_at: "1" },
      { id: "m_1", kind: "place", title: "海边露台", appearance: "", image_count: 1, updated_at: "1" },
    ] } });
    const w = panel(null, ["m_1"]);
    await flushPromises();
    expect(w.findAll("[data-testid^=cv-reuse-]").map((b) => b.attributes("data-testid"))).toEqual(["cv-reuse-m_8"]);
    await w.get("[data-testid=cv-kind-prop]").trigger("click");
    await w.get("[data-testid=cv-reuse-m_9]").trigger("click");
    expect(w.emitted("save")![0][0]).toEqual({ id: "m_9", kind: "prop", files: [] });

    await w.get("[data-testid=cv-material-title]").setValue("藤编篮");
    expect(w.get("[data-testid=cv-material-save]").attributes("disabled")).toBeDefined();
    const input = w.get("[data-testid=cv-material-file]");
    const file = new File(["x"], "a.png", { type: "image/png" });
    Object.defineProperty(input.element, "files", { value: [file] });
    await input.trigger("change");
    await w.get("[data-testid=cv-material-save]").trigger("click");
    expect(w.emitted("save")![1][0]).toMatchObject({ id: undefined, kind: "prop", text: { title: "藤编篮", appearance: "" }, files: [file] });
  });

  it("asks before removing and stops at the project limit", async () => {
    const w = panel(place);
    await w.get("[data-testid=cv-material-remove]").trigger("click");
    expect(w.emitted("remove")).toBeUndefined();
    await w.get("[data-testid=cv-material-remove-confirm]").trigger("click");
    expect(w.emitted("remove")).toHaveLength(1);
    expect(panel(null, ["1", "2", "3", "4", "5", "6"]).text()).toContain("每个项目最多 6 个");
  });
});

describe("保存素材", () => {
  const detail = { id: "P1", shots: [], subjects: [] } as unknown as WebProjectDetail;

  it("creates once, then places it in the project", async () => {
    const store = useWebProjectStore();
    store.currentProject = detail;
    post.mockResolvedValue({ data: { id: "m_7" } });
    put.mockResolvedValue({ data: { ...detail, shots: [{ subject_stale: ["m_7"] }] } });
    const id = await store.saveMaterialDraft({ kind: "place", text: { title: "厨房", appearance: "" }, files: [] });
    expect(id).toBe("m_7");
    expect(post.mock.calls[0][1]).toEqual({ kind: "place", title: "厨房", appearance: "", images: [] });
    expect(put.mock.calls[0].slice(0, 2)).toEqual(["/api/v1/web/projects/P1/materials/m_7", { shots: null }]);
    expect(store.notice).toContain("待更新");
  });

  it("does not touch the library when only the shots change", async () => {
    const store = useWebProjectStore();
    store.currentProject = detail;
    put.mockResolvedValue({ data: detail });
    await store.saveMaterialDraft({ id: "m_1", kind: "place", files: [], shots: [1] });
    expect(patch).not.toHaveBeenCalled();
    expect(put.mock.calls[0][1]).toEqual({ shots: [1] });
  });
});

it("镜头面板按场景道具的原因重拍", async () => {
  const w = mount(ShotPanel, {
    props: { shot: shots[0], subjects: [goods, place], charsPerSec: 8, versionN: null, durations: [5], submitting: false },
  });
  expect(w.text()).toContain("场景或道具有更新，这个镜头还没拍进去。");
  expect(w.text()).not.toContain("这个镜头用的是旧的");
  const button = w.get("[data-testid=cv-subject-reshoot]");
  await button.trigger("click");
  await button.trigger("click");
  expect(w.emitted("reshoot")).toEqual([["按新的场景和道具重拍", 1]]);
});
