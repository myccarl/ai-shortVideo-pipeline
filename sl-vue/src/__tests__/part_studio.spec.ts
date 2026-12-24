import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { AxiosError } from "axios";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import PartStudio from "@/components/canvas2/PartStudio.vue";
import ShotPanel from "@/components/canvas2/ShotPanel.vue";
import { fetchPartPlan, reshootPart } from "@/api/webApi";
import { useWebProjectStore } from "@/stores/webProjectStore";
import type { StudioShot } from "@/components/studio/studioTypes";
import type { PartPlan, WebProjectDetail } from "@/types/web";

vi.mock("@/api/webApi", async (original) => ({
  ...await original<typeof import("@/api/webApi")>(),
  fetchPartPlan: vi.fn(), reshootPart: vi.fn(),
}));

const shot = (tier = ""): StudioShot => ({
  index: 0, no: 1, currentVersion: 1, isReviewing: true, status: "waiting_review", narration: "", duration: 6,
  versions: [{ n: 1, url: "/v1", tier }], raw: { versions: [] },
}) as unknown as StudioShot;

/** 像后端一样按位置报价：6 秒的镜头 */
function plan(q: { start?: number; length?: number }, middle = [3, 4, 5]): PartPlan {
  const length = q.length ?? 3;
  const start = q.start ?? 6 - length;
  const toEnd = start >= 6 - length - 0.25;
  return {
    plan_id: `p-${start}-${length}`, version: 1, duration_sec: 6, start_sec: toEnd ? 6 - length : start,
    end_sec: toEnd ? 6 : start + length, length_sec: length, to_end: toEnd, tail_lengths: [3, 4, 5], middle_lengths: middle,
    provider: toEnd ? "kling4_flash" : "kling3", provider_label: toEnd ? "可灵 4.0 Flash（Omni）" : "可灵 3.0",
    other_model: !toEnd, cost_cny: length * 1.5,
  };
}

async function open() {
  const store = useWebProjectStore();
  store.currentProject = { id: "p", status: "reviewing" } as WebProjectDetail;
  const w = mount(PartStudio, { props: { projectId: "p", shot: shot(), versionN: 1, vertical: true } });
  await flushPromises();
  return { w, store };
}
async function settle() {
  await vi.advanceTimersByTimeAsync(300);
  await flushPromises();
}
const CONFIRM = '[data-testid="cv-part-confirm"]';
const WINDOW = '[data-testid="cv-part-window"]';

describe("重拍片段", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.resetAllMocks();
    setActivePinia(createPinia());
    vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => undefined);
    vi.mocked(fetchPartPlan).mockImplementation(async (_id, _index, q) => plan(q));
  });
  afterEach(() => vi.useRealTimers());

  it("挪了位置要等新报价，确认时带的是新报价", async () => {
    const { w, store } = await open();
    expect(w.get('[data-testid="cv-part-range"]').text()).toContain("3.0–6.0");
    expect(w.get(CONFIRM).attributes("disabled")).toBeDefined(); // 还没写怎么改
    await w.get('[data-testid="cv-part-note"]').setValue("手稳一点");
    for (let i = 0; i < 10; i++) await w.get(WINDOW).trigger("keydown", { key: "ArrowLeft" });
    expect(w.get(CONFIRM).attributes("disabled")).toBeDefined();
    await settle();
    expect(fetchPartPlan).toHaveBeenCalledTimes(2); // 连着挪只问一次价
    expect(w.get('[data-testid="cv-part-model"]').text()).toContain("可灵 3.0");
    await w.get(CONFIRM).trigger("click");
    await flushPromises();
    const sent = vi.mocked(reshootPart).mock.calls[0][2];
    expect(sent.start_sec).toBeCloseTo(2);
    expect(sent).toMatchObject({ version: 1, length_sec: 3, note: "手稳一点" });
    expect(store.currentProject?.status).toBe("generating");
    expect(w.emitted("close")).toHaveLength(1);
  });

  it("换长度时不会超出镜头，价格跟着变", async () => {
    const { w } = await open();
    await w.get('[data-testid="cv-part-length-5"]').trigger("click");
    await settle();
    expect(w.get('[data-testid="cv-part-range"]').text()).toContain("1.0–6.0");
    expect(w.get(CONFIRM).text()).toContain("7.50");
  });

  it("模型不能指定结尾画面时，框固定在结尾", async () => {
    vi.mocked(fetchPartPlan).mockImplementation(async (_id, _index, q) => plan(q, []));
    const { w } = await open();
    await w.get(WINDOW).trigger("keydown", { key: "ArrowLeft" });
    await settle();
    expect(fetchPartPlan).toHaveBeenCalledTimes(1);
    expect(w.get('[data-testid="cv-part-place"]').text()).toContain("只能拍到镜头结尾");
  });

  it("报价过期就重新核价，不会按旧价拍", async () => {
    vi.mocked(reshootPart).mockRejectedValue(new AxiosError("x", "409", undefined, undefined, { status: 409, data: {} } as never));
    const { w } = await open();
    await w.get('[data-testid="cv-part-note"]').setValue("手稳一点");
    await w.get(CONFIRM).trigger("click");
    await flushPromises();
    expect(w.get('[data-testid="cv-part-warning"]').text()).toContain("重新确认");
    expect(fetchPartPlan).toHaveBeenCalledTimes(2);
    expect(w.emitted("close")).toBeUndefined();
  });

  it("拍不了时说明原因，可以重试", async () => {
    vi.mocked(fetchPartPlan).mockRejectedValue(new AxiosError("x", "400", undefined, undefined, { status: 400, data: { detail: "这个镜头太短" } } as never));
    const { w } = await open();
    expect(w.get('[data-testid="cv-part-warning"]').text()).toContain("太短");
    expect(w.find(CONFIRM).exists()).toBe(false);
  });

  it("样片上没有这个入口", () => {
    const panel = (tier: string) => mount(ShotPanel, {
      props: { shot: shot(tier), versionN: 1, durations: [5], charsPerSec: 4, submitting: false, canGrab: true },
    }).find('[data-testid="cv-part"]').exists();
    expect(panel("")).toBe(true);
    expect(panel("draft")).toBe(false);
  });
});
