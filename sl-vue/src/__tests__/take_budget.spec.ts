import { mount, flushPromises } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";
import { setupLocale } from "@/i18n";
import TakeBudgetPanel from "@/components/canvas2/TakeBudgetPanel.vue";
import TakeReceipt from "@/components/canvas2/TakeReceipt.vue";
import { quoteTakes } from "@/api/webApi";
import type { TakeQuote } from "@/types/web";

vi.mock("@/api/webApi", () => ({
  quoteTakes: vi.fn(), choiceKey: () => "confirm-1", extractApiError: () => "请重新报价",
}));

const props = { projectId: "p", index: 1, action: "reshoot" as const, candidates: 2, note: "接拍", rechain: true, submitting: false };
const quote: TakeQuote = {
  quote_id: "q", action: "reshoot", source: "chain", picked: 0, chained_from: 2, candidates: 2,
  retries_per_take: 0, max_video_calls: 2, model: "test", image_cny: 0, video_cny: 6,
  review_cny: .5, retry_cny: 0, compose_cny: 0, later_compose_cny: .25, spent_cny: 12,
  reserved_cny: 3, total_cny: 6.5, project_remaining_cny: 7, workspace_remaining_cny: 8, affordable: true,
};

describe("confirmed take budgets", () => {
  afterEach(() => setupLocale("zh"));

  it("shows the Russian spending cap separately from the later assembly estimate", async () => {
    await setupLocale("ru");
    vi.mocked(quoteTakes).mockResolvedValueOnce(quote);
    const wrapper = mount(TakeBudgetPanel, { props });
    await flushPromises();
    expect(wrapper.text()).toContain("С последнего кадра предыдущего клипа (v2)");
    expect(wrapper.text()).toContain("Пересъёмка кадра 2 · 2 версии");
    expect(wrapper.findAll("dl dd").map((item) => item.text())).toEqual(["¥12,00", "¥3,00", "¥7,00", "¥8,00"]);
    expect(wrapper.get("dl").text()).toContain("Осталось в бюджете проекта");
    expect(wrapper.text()).toContain("Сборка ролика оплачивается отдельно и обойдётся примерно в ¥0,25");
    expect(wrapper.get("tfoot td").text()).toBe("¥6,50");
    const confirm = wrapper.get("[data-testid=take-buy]");
    expect(confirm.text()).toBe("Подтвердить пересъёмку · не более ¥6,50");
    expect(wrapper.emitted("buy")).toBeUndefined();
    await confirm.trigger("click");
    expect(wrapper.emitted("buy")?.[0][0]).toMatchObject({ max_cost_cny: 6.5 });
  });

  it("updates the Russian breakdown for retries with unlimited budgets", async () => {
    await setupLocale("ru");
    const unlimited = { ...quote, project_remaining_cny: null, workspace_remaining_cny: null };
    vi.mocked(quoteTakes).mockResolvedValueOnce(unlimited).mockResolvedValueOnce({
      ...unlimited, retries_per_take: 1, max_video_calls: 4, retry_cny: 6.5, total_cny: 13,
    });
    const wrapper = mount(TakeBudgetPanel, { props });
    await flushPromises();
    expect(wrapper.findAll("dl dd").map((item) => item.text())).toEqual([
      "¥12,00", "¥3,00", "без ограничений", "без ограничений",
    ]);
    await wrapper.get("input").setValue(true);
    await flushPromises();
    expect(wrapper.text()).toContain("Максимальное количество генераций — 4");
    expect(wrapper.findAll("tbody td").map((item) => item.text())).toEqual([
      "¥0,00", "¥6,00", "¥0,50", "¥6,50", "¥0,00",
    ]);
    expect(wrapper.get("tfoot td").text()).toBe("¥13,00");
    expect(wrapper.get("[data-testid=take-buy]").text()).toContain("не более ¥13,00");
    expect(wrapper.emitted("buy")).toBeUndefined();
  });

  it("includes the optional round in both Russian totals and keeps zero balances visible", async () => {
    await setupLocale("ru");
    vi.mocked(quoteTakes).mockResolvedValueOnce({ ...quote, project_remaining_cny: 20, workspace_remaining_cny: 20 })
      .mockResolvedValueOnce({ ...quote, project_remaining_cny: 0, affordable: false });
    const policy = { mode: "auto" as const, extra: 8, revision: 3 };
    const wrapper = mount(TakeBudgetPanel, { props: { ...props, policy } });
    await flushPromises();
    await wrapper.findAll("input")[2].setValue(true);
    expect(wrapper.text()).toContain("Максимальное количество генераций — 4");
    expect(wrapper.get("tfoot td").text()).toBe("¥13,00");
    expect(wrapper.get("[data-testid=take-buy]").text()).toContain("не более ¥13,00");
    await wrapper.get("[data-testid=take-buy]").trigger("click");
    expect(wrapper.emitted("buy")?.[0][0]).toMatchObject({ max_cost_cny: 6.5, extra_max_cny: 6.5 });
    await wrapper.setProps({ candidates: 1 });
    await flushPromises();
    expect(wrapper.findAll("dl dd")[2].text()).toBe("¥0,00");
    expect(wrapper.get("[data-testid=take-buy]").attributes("disabled")).toBeDefined();
  });

  it("keeps the English confirmation compact and formatted with decimal points", async () => {
    await setupLocale("en");
    vi.mocked(quoteTakes).mockResolvedValueOnce(quote);
    const wrapper = mount(TakeBudgetPanel, { props });
    await flushPromises();
    expect(wrapper.find("table").exists()).toBe(false);
    expect(wrapper.text()).toContain("Continues previous shot v2 Last frame");
    expect(wrapper.get("[data-testid=take-buy]").text()).toContain("¥6.50");
    expect(wrapper.text()).toContain("¥0.25");
  });

  it("shows all components and submits the displayed quote once explicitly confirmed", async () => {
    vi.mocked(quoteTakes).mockResolvedValueOnce(quote);
    const w = mount(TakeBudgetPanel, { props });
    await flushPromises();
    for (const text of ["接上一镜 v2", "图片 ¥0.00", "视频 ¥6.00", "评审 ¥0.50", "上限 ¥6.50", "已预留 ¥3.00"]) {
      expect(w.text()).toContain(text);
    }
    expect(w.emitted("buy")).toBeUndefined();
    await w.get("[data-testid=take-buy]").trigger("click");
    expect(w.emitted("buy")).toEqual([[{ request_id: "confirm-1", quote_id: "q", max_cost_cny: 6.5,
      retries_per_take: 0, rechain: true }]]);
  });

  it("ignores a late quote and disables unaffordable retries", async () => {
    let complete!: (q: TakeQuote) => void;
    vi.mocked(quoteTakes).mockReturnValueOnce(new Promise(resolve => { complete = resolve; }))
      .mockResolvedValueOnce({ ...quote, retries_per_take: 1, affordable: false, max_video_calls: 4, total_cny: 14 });
    const w = mount(TakeBudgetPanel, { props });
    await w.get("input").setValue(true);
    await flushPromises();
    complete(quote);
    await flushPromises();
    expect(w.text()).toContain("最多生成 4 次视频");
    expect(w.text()).toContain("余额不足");
    expect(w.get("[data-testid=take-buy]").attributes("disabled")).toBeDefined();
  });

  it("exposes unverified usage and the amount released after a partial purchase", () => {
    const w = mount(TakeReceipt, { props: { batch: {
      batch_id: "b", request_id: "order-23", status: "partial", quote, versions: [{ slot: 1, n: 3 }], failed: [2], settled_cny: 3.25,
      released_cny: 3.25, billing_status: "unverified", receipts: [{ id: "one", slot: 1, retry: 0, kind: "video",
        state: "unknown", amount_cny: 3, actual_cny: null, task_id: "job-1" }],
    } } });
    for (const text of ["部分成功", "批次 b", "原报价", "第 1 版 → v3", "待核实", "释放 ¥3.25", "order-23", "未成功的序号 2", "任务号 job-1"]) {
      expect(w.text()).toContain(text);
    }
  });

  it("keeps the amount and the job of a refunded step", () => {
    const w = mount(TakeReceipt, { props: { batch: {
      batch_id: "b", request_id: "order-24", status: "failed", quote, settled_cny: 0, released_cny: 6.5, billing_status: "released",
      receipts: [{ id: "one", slot: 1, retry: 0, kind: "video", state: "unknown", amount_cny: 0, actual_cny: null, task_id: "job-1",
        confirmed: { result: "refunded", amount_cny: 3, at: "2026-12-29T02:30:00+00:00" } }],
    } } });
    expect(w.text()).toContain("已退款 ¥3.00");
    expect(w.text()).toContain("任务号 job-1");
    expect(w.text()).not.toContain("待核实");
  });
});

it("never stacks an extra low-score round with artifact retries or a blind choice", async () => {
  vi.mocked(quoteTakes).mockResolvedValue(quote);
  const policy = { mode: "auto" as const, extra: 8, revision: 3 };
  const w = mount(TakeBudgetPanel, { props: { ...props, policy } });
  await flushPromises();
  const inputs = () => w.findAll("input");
  await inputs()[2].setValue(true);
  expect(w.get("[data-testid=take-buy]").text()).toContain("¥13.00");
  await inputs()[1].setValue(true);
  await flushPromises();
  expect(inputs()).toHaveLength(2);
  await w.get("[data-testid=take-buy]").trigger("click");
  expect(w.emitted("buy")![0][0]).toMatchObject({blind:true, max_cost_cny:6.5});
  expect(w.emitted("buy")![0][0]).not.toHaveProperty("extra_max_cny");
  await inputs()[1].setValue(false);
  await inputs()[0].setValue(true);
  await flushPromises();
  expect(inputs()).toHaveLength(2);
});
