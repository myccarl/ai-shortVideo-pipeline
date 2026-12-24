import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";
import { buildCanvasGraph, CHARACTER_ID } from "@/components/canvas2/canvasGraph";
import CharacterNode from "@/components/canvas2/CharacterNode.vue";
import CharacterPanel from "@/components/canvas2/CharacterPanel.vue";
import ShotPanel from "@/components/canvas2/ShotPanel.vue";
import type { StudioShot } from "@/components/studio/studioTypes";
import type { ProductSubject, ProjectCharacter, WebShot } from "@/types/web";

const hero: ProjectCharacter = {
  key: "c_1", title: "阿宁", description: "咖啡店主", one_off: false, has_image: true, version: "a", latest_version: "b", stale: true,
};
const product: ProductSubject = {
  kind: "product", title: "杯", id: "p_1", appearance: "", version: "1", latest_version: "1", stale: false,
};

function shot(index: number, patch: Partial<WebShot> = {}): StudioShot {
  const raw = {
    index, clip_no: index + 1, clip_id: "c" + index, narration_segment: "旁白", narration_limit: 40,
    scene_summary: "桌面", image_prompt: "杯子", kling_prompt: "展示杯子", duration_sec: 5, status: "locked",
    regen_count: 0, dirty_reason: "", editable: false, reshootable: true, preview_asset_id: "", preview_url: "",
    estimated_cost_cny: 1.5, ...patch,
  } as WebShot;
  return {
    raw, index, no: index + 1, status: raw.status, duration: 5, narration: "旁白", scene: "桌面",
    versions: [], currentVersion: 1, thumbUrl: "", isReviewing: false,
  };
}

describe("主角在画布上", () => {
  const shots = [shot(0, { character_stale: true, frame_pickable: true }), shot(1, { subject_refs: ["p_1"] })];

  it("links to every shot and marks only the ones with the old look", () => {
    const { nodes, edges } = buildCanvasGraph({ shots, character: hero, subjects: [product], finalUrl: "", aspectRatio: "9:16" });
    const links = edges.filter((e) => e.source === CHARACTER_ID);
    expect(links.map((e) => [e.target, e.label])).toEqual([["frame-0", "定妆照换了"], ["text-1", undefined]]);
    expect(String(links[0].class)).toContain("edge-asset-stale");
    expect(links[1].class).toBe("edge-character");
    // products sit below the character and route in their own lane
    const y = (id: string) => nodes.find((n) => n.id === id)!.position.y;
    expect(y("subject-p_1")).toBeGreaterThan(y(CHARACTER_ID));
    expect(edges.find((e) => e.source === "subject-p_1")!.data).toEqual({ lane: 1 });
  });

  it("adds nothing when the project has no character", () => {
    const { nodes, edges } = buildCanvasGraph({ shots, finalUrl: "", aspectRatio: "9:16" });
    expect(nodes.some((n) => n.type === "character")).toBe(false);
    expect(edges.some((e) => e.source === CHARACTER_ID)).toBe(false);
  });

  it("falls back to the name when there is no portrait", () => {
    const w = mount(CharacterNode, {
      props: { data: { kind: "character", character: { ...hero, has_image: false }, imageUrl: "", count: 2 } },
      global: { stubs: { Handle: true } },
    });
    expect(w.find("img").exists()).toBe(false);
    expect(w.text()).toContain("有新定妆照");
  });

  const panel = (completed: boolean) => mount(CharacterPanel, {
    props: { projectId: "P1", character: hero, shots, completed, submitting: false },
    global: { stubs: { RouterLink: true } },
  });

  it("offers a free sync while shooting and lists the outdated shots", async () => {
    const w = panel(false);
    await w.get("[data-testid=cv-character-sync]").trigger("click");
    expect(w.emitted("sync")).toHaveLength(1);
    expect(w.text()).toContain("镜头 1");
    expect(w.text()).not.toContain("镜头 2");
  });

  it("points to the quoted update list once the video is finished", () => {
    const w = panel(true);
    expect(w.find("[data-testid=cv-character-sync]").exists()).toBe(false);
    expect(w.text()).toContain("更新清单");
  });

  it("quotes before reshooting a shot with the old look", async () => {
    const w = mount(ShotPanel, { props: { shot: shots[0], charsPerSec: 8, versionN: null, durations: [5], submitting: false } });
    expect(w.get("[data-testid=cv-character-stale]").text()).toContain("旧的定妆照");
    const button = w.get("[data-testid=cv-subject-reshoot]");
    await button.trigger("click");
    expect(w.emitted("reshoot")).toBeUndefined();
    expect(button.text()).toContain("¥1.50");
    await button.trigger("click");
    expect(w.emitted("reshoot")).toEqual([["换成角色的新定妆照", 1]]);
  });
});
