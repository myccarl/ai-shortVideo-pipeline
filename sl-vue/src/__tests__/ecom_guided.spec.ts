import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("vue-router", () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock("@/api/ecomApi", () => ({
  fetchEcomJob: vi.fn(),
  listBrandKits: vi.fn(async () => ({ brand_kits: [], logo_positions: [] })),
  approveEcomPlan: vi.fn(),
  decideEcomShot: vi.fn(),
  uploadEcomFootage: vi.fn(),
  continueEcomJob: vi.fn(),
  rewriteEcomLines: vi.fn(),
  ecomReviewFileUrl: (id: string) => `/jobs/${id}/review-file`,
}));

import * as api from "@/api/ecomApi";
import EcomJobView from "@/views/ecom/EcomJobView.vue";
import { clientFee, type EcomJobDetail, type GuidedPlan, type GuidedShot } from "@/types/ecom";

const shot = (index: number, over: Partial<GuidedShot> = {}): GuidedShot => ({
  index, role: "hook", type: "scene", part: "", narration: `第${index}句`, onscreen_text: `画面${index}`, image_index: 0,
  start: index * 5, seconds: 5, source: "ai", ai_price: 3, step: "waiting", needs: "", needs_note: "", score: null,
  takes: [], clip_url: "", frame_url: "", ...over,
});
const LOCAL = { type: "cta", source: "local", ai_price: null } as const;

function job(status: string, plan: Partial<GuidedPlan>): EcomJobDetail {
  return {
    job_id: "g-1", source: "web", status, status_label: status, resumable: false, title: "手冲壶", created_at: "", updated_at: "u",
    cover_url: "/c", duration_sec: 10, cost: { items: [] }, error: "", spec: {}, progress: { stages: [], percent: 0, current: "" },
    playbook: "", compliance_flags: [], claims_removed: [], asset_warnings: [], video_problems: [], shots: [],
    video_url: status === "done" ? "/v" : "", download_url: status === "done" ? "/v?download=1" : "", image_urls: ["/i/0"],
    guided: { stage: "quote", shots: [], seconds: 10, spent: 0.1, to_spend: 6.05, budget: 20, max_budget: 50, can_continue: false, ...plan },
  } as unknown as EcomJobDetail;
}

async function open(detail: EcomJobDetail) {
  vi.mocked(api.fetchEcomJob).mockResolvedValue(detail);
  const w = mount(EcomJobView, { props: { id: "g-1" } });
  await flushPromises();
  return w;
}
afterEach(() => { vi.clearAllMocks(); localStorage.clear(); });

describe("quote", () => {
  const quote = (over: Partial<GuidedPlan> = {}) =>
    job("waiting", { shots: [shot(0), shot(1), shot(2, LOCAL)], ...over });

  it("adds up the price as shots change, then sends exactly what was chosen", async () => {
    const w = await open(quote());
    expect(w.get("[data-testid=quote-total]").text()).toBe("¥6.15");
    await w.get("[data-testid=quote-shot-1] [data-source=local]").trigger("click");
    expect(w.get("[data-testid=quote-total]").text()).toBe("¥3.15");
    expect(w.find("[data-testid=quote-shot-2] button").exists()).toBe(false);
    await w.get("[data-testid=quote-shot-0] textarea").setValue("新的一句");
    vi.mocked(api.approveEcomPlan).mockResolvedValue(job("running", { stage: "shoot", shots: [shot(0)] }));
    await w.get("[data-testid=quote-approve]").trigger("click");
    await flushPromises();
    expect(api.approveEcomPlan).toHaveBeenCalledTimes(1);
    expect(api.approveEcomPlan).toHaveBeenCalledWith("g-1", { total_cny: 3.15, budget_cny: null, shots: [
      { index: 0, source: "ai", narration: "新的一句" }, { index: 1, source: "local", narration: "第1句" },
      { index: 2, source: "local", narration: "第2句" },
    ] });
    expect(w.find("[data-testid=guided-shoot]").exists()).toBe(true);
    w.unmount();
  });

  it("says when the film runs longer than chosen", async () => {
    const w = await open(quote({ seconds: 29, target_sec: 15 }));
    expect(w.get("[data-testid=quote-long]").text()).toContain("29 秒");
    w.unmount();
    const ok = await open(quote({ seconds: 16, target_sec: 15 }));
    expect(ok.find("[data-testid=quote-long]").exists()).toBe(false);
    expect(ok.find("[data-testid=quote-short]").exists()).toBe(false);
    ok.unmount();
    const brief = await open(quote({ seconds: 21.6, target_sec: 30 }));
    expect(brief.get("[data-testid=quote-short]").text()).toContain("22 秒");
    brief.unmount();
  });

  it("needs an explicit yes to go over the limit", async () => {
    const w = await open(quote({ budget: 5 }));
    const go = w.get("[data-testid=quote-approve]");
    expect(go.attributes("disabled")).toBeDefined();
    await w.get("[data-testid=quote-raise]").setValue(true);
    vi.mocked(api.approveEcomPlan).mockResolvedValue(quote());
    await go.trigger("click");
    await flushPromises();
    expect(vi.mocked(api.approveEcomPlan).mock.calls[0][1].budget_cny).toBe(7);
    w.unmount();
  });

  it("keeps other choices when footage is uploaded", async () => {
    const w = await open(quote());
    await w.get("[data-testid=quote-shot-1] [data-source=local]").trigger("click");
    vi.mocked(api.uploadEcomFootage).mockResolvedValue(
      quote({ to_spend: 3.05, shots: [shot(0, { source: "footage" }), shot(1), shot(2, LOCAL)] }));
    const input = w.get("[data-testid=quote-footage-0]");
    Object.defineProperty(input.element, "files", { value: [new File(["x"], "a.mp4", { type: "video/mp4" })], configurable: true });
    await input.trigger("change");
    await flushPromises();
    expect(w.get("[data-testid=quote-shot-0] [data-source=footage]").attributes("aria-pressed")).toBe("true");
    expect(w.get("[data-testid=quote-shot-1] [data-source=local]").attributes("aria-pressed")).toBe("true");
    expect(w.get("[data-testid=quote-total]").text()).toBe("¥0.15");
    w.unmount();
  });
});

describe("shooting", () => {
  const asked = shot(0, { step: "needs", needs: "mismatch", needs_note: "吊牌多了一块", takes: [{ take: 1, selected: false, url: "/t1" }] });

  it("asks about the shot and sends one decision", async () => {
    const w = await open(job("waiting", { stage: "shoot", shots: [asked, shot(1, { step: "done" })], to_spend: 0 }));
    expect(w.get("[data-testid=ask-0]").text()).toContain("吊牌多了一块");
    vi.mocked(api.decideEcomShot).mockResolvedValue(job("queued", { stage: "shoot", shots: [shot(0, { step: "decided" })] }));
    await w.get("[data-testid=ask-use]").trigger("click");
    await flushPromises();
    expect(api.decideEcomShot).toHaveBeenCalledWith("g-1", 0, { action: "use", take: 1 });
    expect(w.find("[data-testid=ask-0]").exists()).toBe(false);
    w.unmount();
  });

  it("says when a retake raises the limit", async () => {
    const w = await open(job("waiting", { stage: "shoot", shots: [asked], spent: 19, to_spend: 0 }));
    expect(w.get("[data-testid=ask-retake]").text()).toContain("¥22");
    vi.mocked(api.decideEcomShot).mockRejectedValue(new Error("no"));
    await w.get("[data-testid=ask-retake]").trigger("click");
    await flushPromises();
    expect(api.decideEcomShot).toHaveBeenCalledWith("g-1", 0, { action: "retake", budget_cny: 22 });
    expect(w.find("[data-testid=ask-0]").exists()).toBe(true);
    w.unmount();
  });
});

describe("finished video", () => {
  it("shows cost, what is left, and changes one shot", async () => {
    clientFee(50);
    const takes = [{ take: 1, selected: false, url: "/t1" }, { take: 2, selected: true, url: "/t2" }];
    const w = await open(job("done", { stage: "done", spent: 6.1, to_spend: 0, shots: [shot(0, { step: "done" }), shot(1, { step: "done", takes })] }));
    expect(w.text()).toContain("一共花 ¥6.10");
    expect(w.text()).toContain("¥43.90");
    expect(w.get("[data-testid=review-download]").attributes("href")).toContain("download=1");
    expect(w.get("[data-testid=review-file]").attributes("href")).toContain("/review-file");
    await w.get("[data-testid=review-shot-1]").trigger("click");
    vi.mocked(api.decideEcomShot).mockResolvedValue(job("queued", { stage: "shoot", shots: [shot(1)] }));
    await w.get("[data-testid=review-use-1]").trigger("click");
    await flushPromises();
    expect(api.decideEcomShot).toHaveBeenCalledWith("g-1", 1, { action: "use", take: 1 });
    w.unmount();
  });

  it("changes several lines at once, warns when the picture is too short, and films nothing", async () => {
    const w = await open(job("done", { stage: "done", spent: 6.1, to_spend: 0, voice_cny_per_char: 0.0005, shots: [
      shot(0, { step: "done", seconds: 2.2, narration: "四个字啊", clip_seconds: 3 }), shot(1, { step: "done", ...LOCAL, clip_seconds: null })] }));
    expect(w.find("[data-testid=line-actions]").exists()).toBe(false);
    await w.get("[data-testid=review-line]").setValue("五个字了啊");
    expect(w.find("[data-testid=line-long]").exists()).toBe(false);
    await w.get("[data-testid=review-line]").setValue("这一句比原来的长了足足一倍还多");
    expect(w.get("[data-testid=line-long]").text()).toContain("3.0 秒");
    expect(w.find("[data-testid=review-file]").exists()).toBe(false);
    await w.get("[data-testid=review-shot-1]").trigger("click");
    await w.get("[data-testid=review-line]").setValue("  ");
    expect(w.get("[data-testid=review-rewrite]").attributes("disabled")).toBeDefined();
    await w.get("[data-testid=review-line]").setValue("新结尾 ");
    expect(w.find("[data-testid=line-long]").exists()).toBe(false);
    vi.mocked(api.rewriteEcomLines).mockResolvedValue(job("queued", { stage: "shoot", remixing: true, shots: [shot(0)] }));
    await w.get("[data-testid=review-rewrite]").trigger("click");
    expect(api.rewriteEcomLines).toHaveBeenCalledWith("g-1", { budget_cny: null, lines: [
      { index: 0, narration: "这一句比原来的长了足足一倍还多" }, { index: 1, narration: "新结尾" }] });
    await flushPromises();
    expect(w.text()).toContain("不拍新镜头");
    w.unmount();
  });
});
