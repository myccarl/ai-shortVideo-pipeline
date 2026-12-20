import { mount, flushPromises } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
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
        state: "pending", amount_cny: 3, actual_cny: null }],
    } } });
    for (const text of ["部分成功", "批次 b", "原报价", "第 1 版 → v3", "待核实", "释放 ¥3.25", "order-23", "未成功的序号 2"]) {
      expect(w.text()).toContain(text);
    }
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
