import { mount, flushPromises } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import FinalsStudio from "@/components/canvas2/FinalsStudio.vue";
import TakeBudgetPanel from "@/components/canvas2/TakeBudgetPanel.vue";
import { usesDraft } from "@/components/canvas2/canvasGraph";
import { fetchFinalPlan, makeFinals, quoteTakes } from "@/api/webApi";
import { useWebProjectStore } from "@/stores/webProjectStore";
import type { StudioShot } from "@/components/studio/studioTypes";
import type { FinalPlan, TakeQuote, WebProjectDetail } from "@/types/web";

vi.mock("@/api/webApi", async (original) => ({
  ...await original<typeof import("@/api/webApi")>(),
  fetchFinalPlan: vi.fn(), makeFinals: vi.fn(), quoteTakes: vi.fn(),
}));

const shot = (index: number): StudioShot => ({
  index, no: index + 1, currentVersion: 1, versions: [{ n: 1, url: `/v${index}`, tier: "draft" }],
}) as unknown as StudioShot;

/** 像后端一样按勾选报价 */
function plan(chosen: number[]): FinalPlan {
  return {
    plan_id: `p-${chosen.join()}`, total_cny: chosen.length ? chosen.length * 20 + 0.5 : 0,
    shots: [0, 1].map((index) => ({ index, version: 1, cost_cny: 20, selected: chosen.includes(index) })),
    items: chosen.length ? [{ kind: "recompose", cost_cny: 0.5 }] : [],
    skipped: [{ index: 2, reason: "expired" }],
  };
}

async function open(only?: number) {
  const store = useWebProjectStore();
  store.currentProject = { id: "p", status: "completed" } as WebProjectDetail;
  const w = mount(FinalsStudio, { props: { projectId: "p", shots: [0, 1, 2].map(shot), vertical: true, only } });
  await flushPromises();
  return { w, store };
}
const CONFIRM = '[data-testid="cv-finals-confirm"]';

describe("样片出正片", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    setActivePinia(createPinia());
    vi.mocked(fetchFinalPlan).mockImplementation(async (_id, shots) => plan(shots ?? [0, 1]));
  });

  it("去掉一镜后按新报价确认", async () => {
    const { w, store } = await open();
    expect(w.get(CONFIRM).text()).toContain("40.50");
    expect(w.get('[data-testid="cv-finals-skipped"]').text()).toContain("过期");
    let answer!: (p: FinalPlan) => void;
    vi.mocked(fetchFinalPlan).mockReturnValueOnce(new Promise((resolve) => { answer = resolve; }));
    await w.get('[data-testid="cv-final-0"]').trigger("click");
    expect(w.get(CONFIRM).attributes("disabled")).toBeDefined(); // 新价没回来之前不能确认
    answer(plan([1]));
    await flushPromises();
    expect(w.get(CONFIRM).text()).toContain("20.50");
    await w.get(CONFIRM).trigger("click");
    await flushPromises();
    expect(makeFinals).toHaveBeenCalledWith("p", "p-1", [1]);
    expect(store.currentProject?.status).toBe("generating");
    expect(w.emitted("close")).toHaveLength(1);
  });

  it("从镜头进来只勾这一镜；全去掉就不能确认", async () => {
    const { w } = await open(1);
    expect(fetchFinalPlan).toHaveBeenCalledWith("p", [1]);
    await w.get('[data-testid="cv-final-1"]').trigger("click");
    await flushPromises();
    expect(fetchFinalPlan).toHaveBeenLastCalledWith("p", []);
    expect(w.get(CONFIRM).attributes("disabled")).toBeDefined();
  });

  it("计划变了就重新报价，不关闭也不改状态", async () => {
    const { w, store } = await open();
    vi.mocked(makeFinals).mockRejectedValueOnce({ isAxiosError: true, response: { status: 409, data: {} } });
    await w.get(CONFIRM).trigger("click");
    await flushPromises();
    expect(w.get('[role="alert"]').text()).toContain("重新确认");
    expect(fetchFinalPlan).toHaveBeenCalledTimes(2);
    expect(store.currentProject?.status).toBe("completed");
    expect(w.emitted("close")).toBeUndefined();
  });

  it("只看在用的版本是不是样片", () => {
    const s = shot(0);
    expect(usesDraft(s)).toBe(true);
    s.versions.push({ ...s.versions[0], n: 2, tier: "final" });
    s.currentVersion = 2;
    expect(usesDraft(s)).toBe(false);
  });

  it("重拍默认跟随镜头设置，改选后带着选择去报价和确认", async () => {
    vi.mocked(quoteTakes).mockImplementation(async (_p, _i, body) => ({
      quote_id: "q", quality: body.draft === false ? "standard" : "draft", source: "fresh", model: "m",
      affordable: true, retries_per_take: 0, total_cny: 1, image_cny: 0, video_cny: 1, review_cny: 0, retry_cny: 0,
      compose_cny: 0, later_compose_cny: 0, spent_cny: 0, reserved_cny: 0, project_remaining_cny: null, workspace_remaining_cny: null,
    }) as unknown as TakeQuote);
    const w = mount(TakeBudgetPanel, { props: {
      projectId: "p", index: 0, action: "reshoot", note: "亮一点", candidates: 1, rechain: false, submitting: false, drafts: true } });
    await flushPromises();
    const box = w.get<HTMLInputElement>('[data-testid="take-draft"]');
    expect(box.element.checked).toBe(true);
    expect(vi.mocked(quoteTakes).mock.calls[0][2]).not.toHaveProperty("draft");
    await box.setValue(false);
    await flushPromises();
    expect(vi.mocked(quoteTakes).mock.lastCall![2].draft).toBe(false);
    await w.get('[data-testid="take-buy"]').trigger("click");
    expect(w.emitted("buy")![0][0]).toMatchObject({ draft: false });
    await w.setProps({ drafts: false });
    expect(w.find('[data-testid="take-draft"]').exists()).toBe(false);
  });
});
