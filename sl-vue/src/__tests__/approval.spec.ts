import { mount, flushPromises } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import ApprovalPanel from "@/components/ApprovalPanel.vue";
import ApprovalNotice from "@/components/canvas2/ApprovalNotice.vue";
import { getApprovals, inspectApproval, inspectionMedia, saveApproval, type ApprovalReport } from "@/api/approval";
import type { Workspace } from "@/types/account";

vi.mock("@/api/approval", () => ({
  getApprovals: vi.fn(), saveApproval: vi.fn(), inspectApproval: vi.fn(), inspectionMedia: vi.fn(),
}));
const workspaces = [{ id: "one", name: "一" }, { id: "two", name: "二" }] as Workspace[];
const sample: ApprovalReport = {
  policy: { mode: "observe", settings: { min_score: 90, min_margin: 10, sample_percent: 10,
    max_candidates: 4, retry_enabled: false, extra_limit_cny: 0 }, revision: 1, reason: "" },
  target: { model: "image", rule: "v1", reviewer: "critic" },
  evidence: { samples: 100, covered: 100, hits: 85, coverage: 1, agreement: .85, coverage_ci: [.96,1],
    agreement_ci: [.77,.91], ready: true },
  items: [], page: 1, more: false, counts: {}, sampled: 0, reviewed: 0, would_pass: 0,
};

describe("controlled approval", () => {
  it("requires explicit calibration and resets consent after edits", async () => {
    vi.mocked(getApprovals).mockResolvedValue(sample);
    const w = mount(ApprovalPanel, { props: { workspaces } });
    await flushPromises();
    const enable = () => w.findAll("button").find(b => b.text() === "启用自动通过")!;
    expect(enable().attributes("disabled")).toBeDefined();
    const calibrate = w.findAll("input[type=checkbox]")[1];
    await calibrate.setValue(true);
    expect(enable().attributes("disabled")).toBeUndefined();
    await w.get("input[type=number]").setValue("92");
    expect(enable().attributes("disabled")).toBeDefined();
    await calibrate.setValue(true);
    await enable().trigger("click");
    await flushPromises();
    expect(saveApproval).toHaveBeenCalledWith("one","frame", expect.objectContaining({
      revision: 1, min_score: 92, calibrated: true, mode: "auto",
    }));
    w.unmount();
  });

  it("keeps an empty workspace closed, ignores a late response and switches stage", async () => {
    let resolve!: (r: ApprovalReport) => void;
    vi.mocked(getApprovals).mockReturnValueOnce(new Promise(done => { resolve = done; }))
      .mockResolvedValue({ ...sample, policy: { ...sample.policy, mode: "off" },
        evidence: { samples: 0, covered: 0, hits: 0, coverage: null, agreement: null,
          coverage_ci: null, agreement_ci: null, ready: false } });
    const w = mount(ApprovalPanel, { props: { workspaces } });
    await w.get("select").setValue("two");
    await flushPromises();
    resolve(sample);
    await flushPromises();
    expect(w.text()).toContain("暂无样本");
    expect(w.text()).toContain("暂无记录");
    expect(w.text()).toContain("已关闭");
    await w.findAll("select")[1].setValue("video");
    await flushPromises();
    expect(getApprovals).toHaveBeenLastCalledWith("two", "video", 1, false);
    w.unmount();
  });

  it("inspects scoped evidence and submits severe mismatch on the exact row", async () => {
    vi.mocked(getApprovals).mockResolvedValue({ ...sample, sampled: 1, items: [{
      kind: "pass", id: 77, project_id: "p", index: 0, sampled: true, revision: 2, actor: "operator",
      created_at: "2026-12-20", details: { chosen: 3, refs: [{title: "杯",version: "1"}] },
    }] });
    vi.mocked(inspectionMedia).mockResolvedValueOnce("blob:chosen").mockResolvedValueOnce("blob:ref");
    const w = mount(ApprovalPanel, { props: { workspaces } });
    await flushPromises();
    const button = (name: string) => w.findAll("button").find(b => b.text() === name)!;
    await button("复核素材").trigger("click");
    await flushPromises();
    expect(w.findAll("img").map(img=>img.attributes("src"))).toEqual(["blob:chosen","blob:ref"]);
    await w.get("textarea").setValue("瓶身不符");
    await button("严重商品错配并暂停策略").trigger("click");
    await flushPromises();
    expect(inspectApproval).toHaveBeenCalledWith("one","frame",77,"mismatch","瓶身不符");
    w.unmount();
  });

  it("keeps the manual stop available on the canvas", async () => {
    const w = mount(ApprovalNotice, { props: { stage: "frame", policy: {
      revision: 2, mode: "auto", chosen: 2, extra: 0,
    } } });
    expect(w.text()).toContain("策略选用 #2");
    await w.get("button").trigger("click");
    expect(w.emitted("veto")).toEqual([[true]]);
  });
});
