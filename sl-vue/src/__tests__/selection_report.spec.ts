import { mount, flushPromises } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import SelectionReport from "@/components/SelectionReport.vue";
import { selectionReport, selectionEvents, type SelectionReport as Data } from "@/api/accountApi";
import type { Workspace } from "@/types/account";

vi.mock("@/api/accountApi", () => ({ selectionReport: vi.fn(), selectionEvents: vi.fn() }));

const workspaces = [{ id: "a", name: "一" }, { id: "b", name: "二" }] as Workspace[];
const data: Data = {
  workspace_id: "a", median_ms: 1234, p90_ms: 2000, exclusions: {},
  samples: 10, covered: 8, hits: 6, agreement: .75, coverage: .8, override: .25,
  visible: { samples: 4, hits: 2, rate: .5 }, blind: { samples: 4, hits: 4, rate: 1 },
  first_pass: { samples: 0, hits: 0, rate: null }, dimensions: { category: [], rule_version: [], model: [] },
  cost_per_adoption_cny: 2, measured_share: 0, total: 1, page: 1, size: 10,
  details: [{ project_id: "project-a", index: 0, stage: "frame", category: "杯", chosen: 1,
    kind: "adopt", source: "manual", presentation_id: "show1", model: "camera", rule_version: "v1",
    blind: false, exclusion: null, elapsed_ms: 1234, batch_id: "test", input_hash: "hash", simulated: false,
    recommended: 1, top: 1, visible: true, order: [1,2], eligible: [1,2], ranking: [1,2], pairs: [[1,2]],
    created_at: "2026-12-20", cost_cny: 2, measured_cny: 0, round_id: "test" }],
};

describe("selection report", () => {
  it("keeps blind and visible denominators distinct and drills down", async () => {
    vi.mocked(selectionReport).mockResolvedValueOnce(data);
    vi.mocked(selectionEvents).mockResolvedValueOnce({ events: [], more: false });
    const w = mount(SelectionReport, { props: { workspaces } });
    await flushPromises();
    for (const text of ["80%", "75%", "50%", "100%", "暂无样本"]) expect(w.text()).toContain(text);
    await w.get("td button").trigger("click");
    await flushPromises();
    expect(w.get("[data-testid=selection-history]").text()).toContain("1 ＞ 2");
  });

  it("does not restore the previous workspace after a delayed response", async () => {
    let finish!: (value: Data) => void;
    vi.mocked(selectionReport).mockReturnValueOnce(new Promise(resolve => { finish = resolve; }))
      .mockResolvedValueOnce({ ...data, samples: 0, total: 0, details: [], agreement: null });
    const w = mount(SelectionReport, { props: { workspaces } });
    await w.get("select").setValue("b");
    await flushPromises();
    finish(data);
    await flushPromises();
    expect(w.text()).not.toContain("project-a");
    expect(w.text()).toContain("暂无样本");
  });
});
