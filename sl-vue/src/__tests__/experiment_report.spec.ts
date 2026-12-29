import { setupLocale } from "@/i18n";
import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, expect, it, vi } from "vitest";
import ExperimentPreferences from "@/components/ExperimentPreferences.vue";
import ExperimentReport from "@/components/canvas2/ExperimentReport.vue";

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("@/api/client", () => ({ default: api }));
vi.mock("@/api/webApi", () => ({ extractApiError: () => "未授权", buildAuthorizedAssetUrl: (path: string) => path }));
vi.mock("@/stores/auth", () => ({ useAuthStore: () => ({ me: { user_id: "owner", workspace: { id: "demo" } } }) }));

beforeEach(() => vi.resetAllMocks());

const current = {
  evidence_hash: "ab".repeat(32), rules: { version: "v1" }, simulated: true, most_views: ["C"],
  decision: { winner: "B", gap_pp: 6, relative_pp: { B: 9 }, reasons: [] },
  suggestion: "试用俯拍", rows: { B: {
    explanation: "镜头 1", metrics: { views: 11000, completion_rate: 0.41, engagement_rate: 0.056 },
    cost: { total_cny: null, known_cny: 1, missing: ["收尾回执"] }, missing: [], changes: [], derived: [],
    reused: [], excluded: [], shots: [{ shot_id: "s1", clip_no: 1, asset_id: "video", frame: { asset_id: "source" } }],
  } },
};
const frozen = { id: "report", approval: "pending", report: current, can_manage: true };
const props = { root: "/experiment", insights: true };

it("keeps preview read-only and explicitly freezes and approves one evidence ID", async () => {
  api.get.mockResolvedValueOnce({ data: { current, history: [], audit: [] } })
    .mockResolvedValue({ data: { current, history: [frozen], audit: [] } });
  api.post.mockResolvedValue({ data: { id: "report" } });
  const w = mount(ExperimentReport, { props });
  expect(api.get).not.toHaveBeenCalled();
  await w.get("button").trigger("click");
  await flushPromises();
  expect(api.post).not.toHaveBeenCalled();
  expect(w.text()).toContain("领先版 B");
  expect(w.text()).toContain("41.00%");
  expect(w.text()).toContain("已知小计 ¥1.00");
  expect(w.get("a").attributes("href")).toContain("/assets/source");
  await w.findAll("button")[1].trigger("click");
  await flushPromises();
  expect(api.post).toHaveBeenCalledWith("/experiment/reports/freeze", expect.objectContaining({ evidence_hash: current.evidence_hash }));
  const inputs = w.findAll("input");
  await inputs[0].setValue("手冲杯");
  await inputs[1].setValue("product");
  await inputs[2].setValue("采用");
  await w.findAll("button").at(-1)!.trigger("click");
  await flushPromises();
  expect(api.post).toHaveBeenLastCalledWith("/experiment/insights/report/approve",
    expect.objectContaining({ category: "手冲杯", style: "product", reason: "采用" }));
});

it("retains invalidated snapshots without offering approval", async () => {
  api.get.mockResolvedValue({ data: { current, history: [{ ...frozen, invalidated: true }], audit: [] } });
  const w = mount(ExperimentReport, { props });
  await w.get("button").trigger("click");
  await flushPromises();
  await w.get("select").setValue("report");
  expect(w.text()).toContain("证据已失效");
  expect(w.find("input").exists()).toBe(false);
});

async function preferences(simulated: boolean) {
  api.get.mockResolvedValue({ data: [{ evidence_id: "r", preference: "试用俯拍", structure: "镜头 1", why: "B +9", simulated }] });
  const w = mount(ExperimentPreferences, { props: { styleName: "product" } });
  await w.get('[aria-label="品类"]').setValue("手冲杯");
  await w.get('[aria-label="发布账号"]').setValue("account");
  if (simulated) await w.get("input[type=checkbox]").setValue(true);
  await w.get("button").trigger("click");
  await flushPromises();
  return w;
}

it("uses explicit scope and opt-ins, then checks evidence again at submission", async () => {
  const w = await preferences(false);
  expect(w.text()).toContain("B +9");
  expect(await w.vm.apply("主题")).toBe("主题");
  const options = w.findAll("input[type=checkbox]");
  await options[1].setValue(true);
  expect(w.emitted("prioritize")?.at(-1)).toEqual(["手冲杯演示：镜头 1"]);
  await options[2].setValue(true);
  expect(await w.vm.apply("主题")).toContain("创意提示：试用俯拍");
  api.get.mockResolvedValueOnce({ data: [] });
  expect(await w.vm.apply("主题")).toBeNull();
  expect(w.text()).toContain("已失效");
  expect(w.emitted("prioritize")?.at(-1)).toEqual([""]);
});

it("never applies simulation and clears stale suggestions when the scope changes", async () => {
  const w = await preferences(true);
  expect(w.text()).toContain("模拟案例");
  expect(w.findAll("input[type=checkbox]")).toHaveLength(1);
  expect(await w.vm.apply("主题")).toBe("主题");
  await w.setProps({ styleName: "news" });
  expect(w.text()).not.toContain("试用俯拍");
});

it("translates Russian report findings, source labels and approval states", async ({onTestFinished}) => {
  onTestFinished(() => setupLocale("zh"));
  await setupLocale("ru");
  const report = { ...current, limitation: "仅描述同账号下的观察关联，不证明因果或统计显著性。", rows: {
    B: { ...current.rows.B, explanation: "镜头 8 画面", derived: [{reason:"chain_tail_dependency"}],
      missing: ["请绑定唯一且符合计划的主发布"], publication: { manifest:{code:"R"}, traffic_type:"organic", platform:"douyin" } },
  } };
  api.get.mockResolvedValue({ data: { current: report, history: [{ ...frozen, report }], audit: [] } });
  const w = mount(ExperimentReport, { props });
  await w.get("button").trigger("click");
  await flushPromises();
  await w.get("select").setValue("report");
  expect(w.text()).toContain("Изображение в кадре 8");
  expect(w.text()).toContain("Ожидает утверждения");
  expect(w.text()).not.toMatch(/镜头 8|仅描述|请绑定|chain_tail_dependency|organic|pending/);
});
