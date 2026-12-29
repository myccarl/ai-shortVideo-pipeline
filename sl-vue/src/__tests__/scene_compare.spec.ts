import { setupLocale } from "@/i18n";
import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import SceneCompare from "@/components/canvas2/SceneCompare.vue";
import client from "@/api/client";

vi.mock("@/api/client", () => ({
  default: { get: vi.fn(), post: vi.fn() },
}));
vi.mock("@/api/webApi", () => ({
  buildAuthorizedAssetUrl: (u: string) => u,
  extractApiError: (e: { message?: string }) => e?.message || "错误",
}));

const branches = [
  { id: "a", name: "方案A-逐镜", head: 3, baseline: false, archived: false, chosen: true, meta_version: 1 },
  { id: "b", name: "方案B-整场", head: 3, baseline: false, archived: false, chosen: false, meta_version: 1 },
];
const scenes = [
  { id: "s1", name: "场景 1" },
  { id: "s2", name: "场景 2" },
];
const checklistItems = [
  { key: "product_accuracy", label: "商品准确性", desc: "商品一致" },
  { key: "subject_consistency", label: "主体一致性", desc: "主体一致" },
  { key: "action_order", label: "动作顺序", desc: "顺序正确" },
  { key: "shot_coverage", label: "镜头覆盖", desc: "无漏镜" },
  { key: "continuity", label: "连贯性", desc: "衔接自然" },
  { key: "av_sync", label: "音画同步", desc: "对齐" },
  { key: "publishability", label: "可发布性", desc: "清晰" },
];

function mockResponse(overrides: Record<string, unknown> = {}) {
  return {
    data: {
      branches,
      current_adoption: { branch_id: "a", revision: 3, name: "方案A-逐镜" },
      checklist_items: checklistItems,
      decisions: [],
      review_policy: {
        cross_mode_excluded_from_4b: true,
        triggers_auto_approval: false,
        native_whole_scene_status: "未实测（当前仅离线模拟）",
      },
      comparison: {
        scope: "final",
        scene_id: null,
        presentation_id: "p".repeat(64),
        comparison_hash: "c".repeat(64),
        display_order: [
          { side: "left", branch_id: "a", revision: 3 },
          { side: "right", branch_id: "b", revision: 3 },
        ],
        left: {
          branch_id: "a",
          branch_name: "方案A-逐镜",
          branch_head: 3,
          meta_version: 1,
          archived: false,
          revision: 3,
          scope: "final",
          scene_id: null,
          mode: "per_shot",
          models: ["offline-kling3"],
          render_id: "asset-a-final",
          asset_ids: ["asset-a-final"],
          asset_hashes: ["ha"],
          playable_url: "/api/v1/web/assets/asset-a-final",
          segments: [
            { shot_id: "1", clip_no: 1, visual: "杯身", estimated_start: 0, estimated_end: 4, asset_id: "asset-a-final", url: "/api/v1/web/assets/asset-a-final", estimated: false, boundaries_verified: true },
          ],
          planned_seconds: 8,
          measured_seconds: 8,
          duration_delta_sec: 0,
          boundaries_verified: true,
          estimated_boundaries: false,
          transition: "cut",
          reused_items: [{ kind: "frame", label: "复用手选首帧" }],
          input_snapshot: { input_hash: "iha", shots: [], subjects: {} },
          costs: {
            cost_basis: "simulated",
            billing_status: "simulated",
            paid_cny: 4.84,
            maximum_cny: 5.0,
            settled_cny: 4.84,
            released_cny: 0.16,
            unverified_cny: 0,
            measured_coverage: 0,
            simulated_coverage: 1,
            unverified_items: [],
            branch_settled_cny: 4.84,
            branch_unverified_cny: 0,
            branch_reserved_cny: 0,
            reused_origin_cost_cny: 0,
            incremental_quote_cny: 0,
            incremental_quote_basis: "estimated",
            incremental_quote_note: "无需重合成",
            order_ids: ["oa"],
          },
          available: true,
          ready: true,
          planned: {},
          errors: [],
          unavailable_reason: "",
          fallback_quote: null,
          adoption: { is_branch_chosen: true, is_workbench_adopted: true, is_in_final: true },
        },
        right: {
          branch_id: "b",
          branch_name: "方案B-整场",
          branch_head: 3,
          meta_version: 1,
          archived: false,
          revision: 3,
          scope: "final",
          scene_id: null,
          mode: "whole_scene",
          models: ["offline-kling3"],
          render_id: "asset-b-final",
          asset_ids: ["asset-b-final"],
          asset_hashes: ["hb"],
          playable_url: "/api/v1/web/assets/asset-b-final",
          segments: [
            { shot_id: "1", clip_no: 1, visual: "杯身", estimated_start: 0, estimated_end: 6, asset_id: "asset-b-final", url: "/api/v1/web/assets/asset-b-final", estimated: true, boundaries_verified: false },
            { shot_id: "2", clip_no: 2, visual: "注水", estimated_start: 6, estimated_end: 12, asset_id: "asset-b-final", url: "/api/v1/web/assets/asset-b-final", estimated: true, boundaries_verified: false },
          ],
          planned_seconds: 12,
          measured_seconds: 12,
          duration_delta_sec: 0,
          boundaries_verified: false,
          estimated_boundaries: true,
          transition: "cut",
          reused_items: [],
          input_snapshot: { input_hash: "ihb", shots: [], subjects: {} },
          costs: {
            cost_basis: "unverified",
            billing_status: "unverified",
            paid_cny: null,
            maximum_cny: 9.99,
            settled_cny: null,
            released_cny: 0,
            unverified_cny: 9.99,
            measured_coverage: null,
            simulated_coverage: null,
            unverified_items: [{ order_id: "ob", kind: "video", state: "unknown", limit_cny: 9.99, reason: "供应商用量待核实" }],
            branch_settled_cny: 0,
            branch_unverified_cny: 9.99,
            branch_reserved_cny: 0,
            reused_origin_cost_cny: 0,
            incremental_quote_cny: null,
            incremental_quote_basis: "unverified",
            incremental_quote_note: "待核实",
            order_ids: ["ob"],
          },
          available: true,
          ready: true,
          planned: {},
          errors: [],
          unavailable_reason: "",
          fallback_quote: null,
          adoption: { is_branch_chosen: false, is_workbench_adopted: false, is_in_final: true },
        },
        diff: {
          cross_mode: true,
          mode_pair: ["per_shot", "whole_scene"],
          input_hash_equal: false,
          duration_diff_sec: 4,
          cost_diff_cny: null,
          input_diffs: [],
          common_asset_hashes: [],
          excluded_from_4b: true,
          auto_approval_eligible: false,
        },
        ...overrides,
      },
    },
  };
}

describe("SceneCompare", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    HTMLMediaElement.prototype.play = vi.fn().mockResolvedValue(undefined);
    HTMLMediaElement.prototype.pause = vi.fn();
    vi.mocked(client.get).mockResolvedValue(mockResponse());
    vi.mocked(client.post).mockResolvedValue({ data: { choice: "neither", replayed: false } });
  });

  it("renders cost basis, unverified warnings, and estimated whole-scene boundaries", async () => {
    const w = mount(SceneCompare, {
      props: { projectId: "P", branches, scenes, initialBranchId: "a", initialSceneId: "s1" },
    });
    await flushPromises();
    expect(w.text()).toContain("不进入 4b 一致率");
    expect(w.text()).toContain("真实实测 0%（离线模拟 100%）");
    expect(w.text()).toContain("估算边界");
    expect(w.text()).toContain("不是独立视频文件，也不可作为精确裁切点");
    expect(w.text()).toContain("供应商用量待核实");
    expect(w.text()).toContain("无法比较（含待核实项）");
    expect(w.find("[data-testid='cmp-side-right']").text()).toContain("待核实");
  });

  it("holds short clip on last frame without stretching and switches single-side audio", async () => {
    const w = mount(SceneCompare, {
      props: { projectId: "P", branches, scenes, initialBranchId: "a" },
    });
    await flushPromises();
    const lv = w.find("[data-testid='cmp-video-left']").element as HTMLVideoElement;
    const rv = w.find("[data-testid='cmp-video-right']").element as HTMLVideoElement;

    // Seek past left (8s) while right (12s) still playing
    await w.find("[data-testid='cmp-seek']").setValue("9.5");
    expect(w.find("[data-testid='cmp-hold-left']").exists()).toBe(true);
    expect(w.find("[data-testid='cmp-hold-right']").exists()).toBe(false);
    expect(lv.playbackRate).toBe(1);
    expect(rv.playbackRate).toBe(1);

    // Single-side audio toggle
    await w.find("[data-testid='cmp-audio-left']").trigger("click");
    expect(lv.muted).toBe(false);
    expect(rv.muted).toBe(true);

    await w.find("[data-testid='cmp-audio-right']").trigger("click");
    expect(lv.muted).toBe(true);
    expect(rv.muted).toBe(false);

    // Keyboard shortcut M mutes both
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "m" }));
    await flushPromises();
    expect(lv.muted).toBe(true);
    expect(rv.muted).toBe(true);
  });

  it("requires note for neither/issue and submits presentation-bound decision", async () => {
    const w = mount(SceneCompare, {
      props: { projectId: "P", branches, scenes, initialBranchId: "a" },
    });
    await flushPromises();
    // All 7 items must be explicitly reviewed before submit is enabled!
    expect((w.find("[data-testid='cmp-submit']").element as HTMLButtonElement).disabled).toBe(true);
    for (const item of checklistItems) {
      await w.find(`[data-testid='chk-${item.key}-pass']`).trigger("click");
    }
    await w.find("[data-testid='cmp-choose-neither']").trigger("click");
    expect((w.find("[data-testid='cmp-submit']").element as HTMLButtonElement).disabled).toBe(true);

    await w.find("[data-testid='chk-action_order-issue']").trigger("click");
    await w.find("[data-testid='cmp-note']").setValue("注水顺序偏移，均不采用");
    expect((w.find("[data-testid='cmp-submit']").element as HTMLButtonElement).disabled).toBe(false);

    await w.find("[data-testid='cmp-submit']").trigger("click");
    await flushPromises();
    expect(client.post).toHaveBeenCalledWith(
      "/api/v1/web/projects/P/comparisons/decisions",
      expect.objectContaining({
        presentation_id: "p".repeat(64),
        comparison_hash: "c".repeat(64),
        choice: "neither",
        expected_left_head: 3,
        expected_right_head: 3,
        left_asset_ids: ["asset-a-final"],
        right_asset_ids: ["asset-b-final"],
        note: "注水顺序偏移，均不采用",
      }),
    );
  });

  it("blocks adopting historical revision and stale video; resets checklist on swap (issues 1, 3, 5)", async () => {
    const base = mockResponse();
    base.data.comparison.right = {
      ...base.data.comparison.right,
      revision: 2,
      branch_head: 3,
      playable: true,
      ready: false,
      selectable_for_current: false,
      stale_for_current: true,
    } as never;
    vi.mocked(client.get).mockResolvedValueOnce(base);
    const w = mount(SceneCompare, {
      props: { projectId: "P", branches, scenes, initialBranchId: "a" },
    });
    await flushPromises();

    // Historical revision must NOT allow adopting head
    const adoptBtn = w.find("[data-testid='cmp-adopt-right']");
    expect(adoptBtn.exists()).toBe(false);
    expect(w.text()).toContain("历史修订");

    // Stale side cannot be chosen as current input result
    expect((w.find("[data-testid='cmp-choose-right']").element as HTMLButtonElement).disabled).toBe(true);
    expect(w.text()).toContain("未包含当前修订变更");

    // Marking an item issue then swapping must isolate draft state (no leak into swapped presentation)
    await w.find("[data-testid='chk-product_accuracy-issue']").trigger("click");
    await w.find("[data-testid='cmp-note']").setValue("旧草稿异常");
    const swappedResp = mockResponse({ presentation_id: "q".repeat(64) });
    vi.mocked(client.get).mockResolvedValueOnce(swappedResp);
    await w.find("[data-testid='cmp-swap']").trigger("click");
    await flushPromises();
    expect(w.find("[data-testid='chk-product_accuracy-issue']").classes()).not.toContain("active");
    expect((w.find("[data-testid='cmp-note']").element as HTMLTextAreaElement).value).toBe("");
  });

  it("handles rapid swap without stale response overwrite and locks submit while dirty (issue 6)", async () => {
    let resolveFirst!: (val: unknown) => void;
    let resolveSecond!: (val: unknown) => void;
    vi.mocked(client.get)
      .mockResolvedValueOnce(mockResponse())
      .mockImplementationOnce(() => new Promise((r) => { resolveFirst = r; }))
      .mockImplementationOnce(() => new Promise((r) => { resolveSecond = r; }));

    const w = mount(SceneCompare, {
      props: { projectId: "P", branches, scenes, initialBranchId: "a" },
    });
    await flushPromises();

    // Trigger rapid swap twice: A|B -> B|A (slow) -> A|B (fast)
    await w.find("[data-testid='cmp-swap']").trigger("click");
    await w.find("[data-testid='cmp-swap']").trigger("click");
    expect((w.find("[data-testid='cmp-submit']").element as HTMLButtonElement).disabled).toBe(true);

    // Second (latest) resolves with A on left
    resolveSecond(mockResponse({ presentation_id: "2".repeat(64) }));
    await flushPromises();
    // Stale first resolves later with B on left — MUST be ignored!
    resolveFirst(
      mockResponse({
        presentation_id: "1".repeat(64),
        left: mockResponse().data.comparison.right,
        right: mockResponse().data.comparison.left,
      }),
    );
    await flushPromises();
    expect(w.find("[data-testid='cmp-side-left']").text()).toContain("方案A-逐镜");

    // Manual edit to revision selector marks dirty and locks submit until reloaded
    await w.find("[data-testid='cmp-left-rev']").setValue("2");
    await flushPromises();
    expect(w.text()).toContain("请点击「载入对比」");
    expect((w.find("[data-testid='cmp-submit']").element as HTMLButtonElement).disabled).toBe(true);
  });

  it("hides workbench adopt button on scene scope even when ready (r2 issue 1)", async () => {
    const sceneResp = mockResponse({
      scope: "scene",
      scene_id: "s1",
      left: { ...mockResponse().data.comparison.left, scope: "scene", scene_id: "s1", adoption: { is_branch_chosen: false, is_workbench_adopted: false, is_in_final: true } },
      right: { ...mockResponse().data.comparison.right, scope: "scene", scene_id: "s1", selectable_for_current: false, stale_for_current: true, ready: false, adoption: { is_branch_chosen: false, is_workbench_adopted: false, is_in_final: false } },
    });
    vi.mocked(client.get).mockResolvedValueOnce(sceneResp);
    const w = mount(SceneCompare, {
      props: { projectId: "P", branches, scenes, initialBranchId: "a", initialSceneId: "s1" },
    });
    await flushPromises();
    expect(w.find("[data-testid='cmp-adopt-left']").exists()).toBe(false);
    expect(w.find("[data-testid='cmp-adopt-right']").exists()).toBe(false);
    expect(w.text()).toContain("完整成片级");
  });

  it("clears form and keeps notice after successful save; reuses request_id on timeout retry (r2 issue 4)", async () => {
    const w = mount(SceneCompare, {
      props: { projectId: "P", branches, scenes, initialBranchId: "a" },
    });
    await flushPromises();
    for (const item of checklistItems) {
      await w.find(`[data-testid='chk-${item.key}-pass']`).trigger("click");
    }
    await w.find("[data-testid='cmp-choose-left']").trigger("click");

    // 1st attempt fails (timeout) -> must retain draft & request_id
    vi.mocked(client.post).mockRejectedValueOnce(new Error("timeout"));
    await w.find("[data-testid='cmp-submit']").trigger("click");
    await flushPromises();
    const firstReqId = (vi.mocked(client.post).mock.calls[0][1] as { request_id: string }).request_id;
    expect((w.find("[data-testid='cmp-submit']").element as HTMLButtonElement).disabled).toBe(false);

    // 2nd attempt succeeds with SAME request_id -> must clear form & keep success notice!
    vi.mocked(client.post).mockResolvedValueOnce({ data: { choice: "left", replayed: false } });
    await w.find("[data-testid='cmp-submit']").trigger("click");
    await flushPromises();
    const secondReqId = (vi.mocked(client.post).mock.calls[1][1] as { request_id: string }).request_id;
    expect(secondReqId).toBe(firstReqId);
    expect(w.text()).toContain("已追加保存人工对比决策");
    expect((w.find("[data-testid='cmp-submit']").element as HTMLButtonElement).disabled).toBe(true);
    expect(w.find("[data-testid='chk-product_accuracy-pass']").classes()).not.toContain("active");
  });

  it("swaps left/right sides and requests fresh comparison", async () => {
    const w = mount(SceneCompare, {
      props: { projectId: "P", branches, scenes, initialBranchId: "a" },
    });
    await flushPromises();
    vi.mocked(client.get).mockClear();
    await w.find("[data-testid='cmp-swap']").trigger("click");
    await flushPromises();
    expect(client.get).toHaveBeenCalledWith(
      "/api/v1/web/projects/P/comparisons",
      expect.objectContaining({
        params: expect.objectContaining({ left_branch_id: "b", right_branch_id: "a" }),
      }),
    );
  });

  it("blocks choosing unavailable side and displays fallback per-shot quote", async () => {
    vi.mocked(client.get).mockResolvedValueOnce(
      mockResponse({
        right: {
          ...mockResponse().data.comparison.right,
          available: false,
          unavailable_reason: "整场视频缺失",
          fallback_quote: { mode: "per_shot", total_cny: 4.84, affordable: true },
        },
      }),
    );
    const w = mount(SceneCompare, {
      props: { projectId: "P", branches, scenes, initialBranchId: "a" },
    });
    await flushPromises();
    expect(w.text()).toContain("整场视频缺失");
    expect(w.text()).toContain("逐镜替代参考报价");
    expect(w.text()).toContain("¥4.84");
    expect((w.find("[data-testid='cmp-choose-right']").element as HTMLButtonElement).disabled).toBe(true);
  });
});

it("localizes comparison timings and billing warnings in Russian", async ({ onTestFinished }) => {
  onTestFinished(() => setupLocale("zh"));
  await setupLocale("ru");
  vi.mocked(client.get).mockResolvedValue(mockResponse());
  const w = mount(SceneCompare, { props: { projectId: "P", branches, scenes, initialBranchId: "a" } });
  await flushPromises();
  expect(w.text()).toContain("8.00 с");
  expect(w.text()).toContain("Данные поставщика о расходе нужно проверить");
  expect(w.text()).not.toMatch(/供应商用量待核实|未实测|unknown|8.00s/);
  w.unmount();
});
