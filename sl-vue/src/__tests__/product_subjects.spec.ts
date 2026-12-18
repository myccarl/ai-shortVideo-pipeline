import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";
import { buildCanvasGraph, subjectId } from "@/components/canvas2/canvasGraph";
import ShotPanel from "@/components/canvas2/ShotPanel.vue";
import type { StudioShot } from "@/components/studio/studioTypes";
import type { ProductSubject, WebShot } from "@/types/web";

const product: ProductSubject = {
  kind: "product", title: "蓝色随行杯", id: "p_0011223344", appearance: "蓝色", version: "1", latest_version: "2", stale: true,
};

function shot(index: number, patch: Partial<WebShot> = {}): StudioShot {
  const raw: WebShot = {
    index, clip_no: index + 1, clip_id: "c" + index, narration_segment: "旁白", narration_limit: 40,
    scene_summary: "桌面", image_prompt: "杯子", kling_prompt: "展示杯子", duration_sec: 5, status: "pending",
    regen_count: 0, dirty_reason: "", editable: true, preview_asset_id: "", preview_url: "",
    estimated_cost_cny: 1.5, ...patch,
  };
  return {
    raw, index, no: index + 1, status: raw.status, duration: 5, narration: "旁白", scene: "桌面",
    versions: [], currentVersion: 1, thumbUrl: "", isReviewing: raw.status === "waiting_review",
  };
}

function panel(s: StudioShot) {
  return mount(ShotPanel, {
    props: { shot: s, subjects: [product], charsPerSec: 8, versionN: null, durations: [5, 10], submitting: false },
  });
}

describe("商品主体", () => {
  it("counts references, targets a frame or text, and flags only stale edges", () => {
    const refs = [product.id];
    const shots = [
      shot(0, { subject_refs: refs, frame_pickable: true }),
      shot(1, { subject_refs: refs, subject_stale: refs }),
      shot(2),
    ];
    const { nodes, edges } = buildCanvasGraph({ shots, subjects: [product], finalUrl: "", aspectRatio: "9:16" });
    const node = nodes.find((n) => n.type === "subject")!;
    expect(node.id).toBe(subjectId(product.id));
    expect(node.position.x).toBeLessThan(nodes.find((n) => n.type === "text")!.position.x);
    expect(node.data).toMatchObject({ subject: product, count: 2 });
    const links = edges.filter((e) => e.source === node.id);
    expect(links).toHaveLength(2);
    expect(links[0]).toMatchObject({ target: "frame-0", class: "edge-subject" });
    expect(links[1]).toMatchObject({ target: "text-1", label: "商品换了图" });
    expect(links[1].class).toContain("edge-subject-stale");
  });

  it.each([true, false])("saves checked and explicitly cleared references (%s)", async (checked) => {
    const wrapper = panel(shot(0, { subject_refs: checked ? [] : [product.id] }));
    await wrapper.get('input[type="checkbox"]').setValue(checked);
    await wrapper.get('[data-testid="cv-save"]').trigger("click");
    expect(wrapper.emitted("save")?.[0][0]).toMatchObject({ subject_refs: checked ? [product.id] : [] });
    expect(wrapper.emitted("save")?.[0][0]).not.toHaveProperty("visual_prompt");
  });

  it.each(["regenerate", "reshoot"])("quotes before %s and requires a fresh quote if count changes", async (action) => {
    const locked = action === "reshoot";
    const wrapper = panel(shot(0, {
      status: locked ? "locked" : "waiting_review", editable: false, reshootable: locked, subject_stale: [product.id],
    }));
    expect(wrapper.find('input[type="checkbox"]').exists()).toBe(false);
    const button = wrapper.get('[data-testid="cv-subject-reshoot"]');
    await button.trigger("click");
    expect(wrapper.emitted(action)).toBeUndefined();
    expect(button.text()).toContain("¥1.50");
    await wrapper.findAll('[data-testid="cv-candidates"] button')[1].trigger("click");
    await button.trigger("click");
    expect(wrapper.emitted(action)).toBeUndefined();
    expect(button.text()).toContain("¥3.00");
    await button.trigger("click");
    expect(wrapper.emitted(action)).toEqual([["换成商品的新图", 2]]);
  });
});
