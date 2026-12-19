import { mount, flushPromises } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import RefreshMenu from "@/components/canvas2/RefreshMenu.vue";
import { fetchRefreshPlan, refreshProject } from "@/api/webApi";
import { useWebProjectStore } from "@/stores/webProjectStore";
import type { RefreshPlan, WebProjectDetail } from "@/types/web";

vi.mock("@/api/webApi", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/api/webApi")>(),
  fetchRefreshPlan: vi.fn(),
  refreshProject: vi.fn(),
}));

const plan: RefreshPlan = {
  plan_id: "p1",
  total_cny: 4.12,
  items: [
    { kind: "reshoot", index: 1, reasons: ["chain", "subject"], cost_cny: 4 },
    { kind: "recompose", reasons: ["final"], cost_cny: 0.12 },
  ],
};
const trigger = '[data-testid="cv-refresh"]';
const confirm = '[data-testid="cv-refresh-confirm"]';

async function menu(quote = plan) {
  vi.mocked(fetchRefreshPlan).mockResolvedValueOnce(quote);
  const store = useWebProjectStore();
  const project = { id: "coffee", status: "completed" } as WebProjectDetail;
  store.currentProject = project;
  const wrapper = mount(RefreshMenu, { props: { project }, slots: { default: "旧入口" } });
  await flushPromises();
  return { wrapper, store };
}

describe("画布更新清单", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    setActivePinia(createPinia());
  });

  it("没有要更新的镜头时不显示批量入口", async () => {
    const { wrapper } = await menu({ ...plan, items: [], total_cny: 0 });
    expect(wrapper.find(trigger).exists()).toBe(false);
    expect(wrapper.text()).toContain("旧入口");
  });

  it("先显示逐项价格，再按确认过的计划执行", async () => {
    const { wrapper, store } = await menu();
    expect(wrapper.text()).not.toContain("旧入口");
    expect(wrapper.get(trigger).text()).toBe("更新过期的 2 项");
    expect(wrapper.find(confirm).exists()).toBe(false);
    await wrapper.get(trigger).trigger("click");
    expect(wrapper.findAll("li").map(row => row.text())).toEqual([
      "镜头 2接不上上一镜、用的是旧商品图¥4.00", "成片要重新合成¥0.12",
    ]);
    expect(wrapper.get(confirm).text()).toContain("确认更新 · 约 ¥4.12");
    expect(refreshProject).not.toHaveBeenCalled();
    await wrapper.get(confirm).trigger("click");
    await flushPromises();
    expect(refreshProject).toHaveBeenCalledTimes(1);
    expect(refreshProject).toHaveBeenCalledWith("coffee", "p1");
    expect(store.currentProject?.status).toBe("generating");
    expect(wrapper.find(confirm).exists()).toBe(false);
  });

  it("报价改变时自动重查并等待用户再次确认", async () => {
    const { wrapper } = await menu();
    vi.mocked(refreshProject).mockRejectedValueOnce({ isAxiosError: true, response: { status: 409 } });
    vi.mocked(fetchRefreshPlan).mockResolvedValueOnce({ plan_id: "p2", items: [plan.items[1]], total_cny: 0.12 });
    await wrapper.get(trigger).trigger("click");
    await wrapper.get(confirm).trigger("click");
    await flushPromises();
    expect(wrapper.get('[role="alert"]').text()).toContain("重新确认价格");
    expect(wrapper.findAll("li")).toHaveLength(1);
    expect(wrapper.get(confirm).text()).toContain("¥0.12");
    expect(refreshProject).toHaveBeenCalledTimes(1);
    expect(fetchRefreshPlan).toHaveBeenCalledTimes(2);
    await wrapper.get(confirm).trigger("click");
    expect(refreshProject).toHaveBeenLastCalledWith("coffee", "p2");
  });
});
