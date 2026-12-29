import { setupLocale } from "@/i18n";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import ExperimentPreview from "@/components/canvas2/ExperimentPreview.vue";
import SceneStudio from "@/components/canvas2/SceneStudio.vue";
import { demoSnapshot, type Branch } from "@/components/canvas2/sceneStudio";
import type { WebProjectDetail } from "@/types/web";

const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("@/api/client", () => ({ default: { get, post } }));

const branches: Branch[] = [
  { id: "B1", name: "基准方案", head: 2, baseline: true, archived: false, chosen: true, meta_version: 1 },
];

const previewPayload = (hash: string, narration = "手冲总发苦？") => ({
  name: "蓝色手冲杯三版发布实验",
  parent_branch_id: "B1",
  parent_revision: 2,
  source_revision: 2,
  platform: "douyin",
  account: "demo-account",
  traffic_type: "organic",
  window_hours: 72,
  primary_metric: "completion_rate",
  rule_version: "exp-v1",
  is_simulated: true,
  preview_hash: hash,
  charged_cny: 0,
  baseline: {
    branch_id: "B1",
    branch_name: "基准方案",
    selected_revision: 2,
    source_revision: 2,
    final: {
      asset_id: "FINAL",
      sha256: "abcdef1234567890",
      transition: "fade",
      voice: "zh-mock",
      total_seconds: 12,
      provenance: { traced: true, source: "compose_order", order_id: "ORD1" },
    },
    scenes: [],
    shots: [],
    unknowns: [{ scope: "shot:s1", field: "narration", reason: "无回执" }],
    has_unknowns: true,
    is_simulated: true,
  },
  control: {
    label: "R",
    is_control: true,
    branch_id: "B1",
    branch_revision: 2,
    factor: "control",
    factor_label: "原片对照",
    title: "原片对照",
    intentional_changes: [],
    input_diffs: [],
    cascade_redos: [],
    reused_items: [{ kind: "final", label: "保留原片" }],
    pending_outputs: [],
    bgm_intent: null,
    diff_hash: "ctrl",
    status: "ready",
  },
  variants: [
    {
      label: "A",
      is_control: false,
      branch_id: null,
      branch_revision: 1,
      factor: "hook",
      factor_label: "钩子旁白",
      title: "钩子旁白",
      intentional_changes: [{ field: "narration", clip_no: 1, after: narration }],
      input_diffs: [],
      cascade_redos: [],
      reused_items: [{ kind: "video", clip_no: 1 }],
      pending_outputs: [{ kind: "voice", label: "配音" }],
      bgm_intent: null,
      diff_hash: "a",
      status: "draft",
    },
    {
      label: "B",
      is_control: false,
      branch_id: null,
      branch_revision: 1,
      factor: "opening_shot",
      factor_label: "开头画面",
      title: "开头画面",
      intentional_changes: [{ field: "visual", clip_no: 1, after: "俯拍" }],
      input_diffs: [],
      cascade_redos: [{ message: "整场单文件须重做整场", estimated_boundaries: true }],
      reused_items: [],
      pending_outputs: [{ kind: "whole_scene_video", label: "整场重做" }],
      bgm_intent: null,
      diff_hash: "b",
      status: "draft",
    },
    {
      label: "C",
      is_control: false,
      branch_id: null,
      branch_revision: 1,
      factor: "bgm",
      factor_label: "背景音乐",
      title: "背景音乐",
      intentional_changes: [{ field: "bgm", after: { filename: "chill_warm_pad.mp3" } }],
      input_diffs: [],
      cascade_redos: [],
      reused_items: [{ kind: "video", clip_no: 1 }],
      pending_outputs: [{ kind: "bgm", label: "背景音乐" }],
      bgm_intent: {
        filename: "chill_warm_pad.mp3",
        track_id: "chill_warm_pad",
        sha256: "1234",
        license: "generated",
        in_sec: 0,
        out_sec: 12,
        volume_ratio: 0.3,
        fade_in_sec: 0.5,
        fade_out_sec: 0.5,
      },
      diff_hash: "c",
      status: "draft",
    },
  ],
});

beforeEach(() => {
  get.mockReset().mockImplementation(async (url: string) => {
    if (url.endsWith("/experiments/options")) {
      return {
        data: {
          platforms: [{ value: "douyin", label: "抖音" }],
          import_enabled: true,
          traffic_types: [{ value: "organic", label: "自然流量" }],
          primary_metrics: [{ value: "completion_rate", label: "完播率" }],
          bgm_catalog: [
            {
              track_id: "chill_warm_pad",
              filename: "chill_warm_pad.mp3",
              sha256: "1234",
              duration_sec: 30,
              bpm: 90,
              tags: ["chill"],
              license: "generated",
              authorized: true,
              description: "温暖垫音",
            },
          ],
        },
      };
    }
    if (url.includes("/branches/B1/graph")) {
      return {
        data: {
          scenes: [{ id: "sc1", name: "场景 1", members: ["s1"], included: true }],
          shots: { s1: { clip_no: 1, seconds: 4, visual: "杯身", narration: "原旁白" } },
        },
      };
    }
    if (url.endsWith("/experiments")) return { data: { experiments: [] } };
    if (url.endsWith("/studio")) return { data: { branches, history: [] } };
    return {
      data: {
        ...demoSnapshot({ id: "P", shots: [{ clip_no: 1, scene_summary: "杯身", duration_sec: 4 }] } as WebProjectDetail),
        branch_id: "B1",
        revision: 2,
      },
    };
  });
  post.mockReset();
});

describe("ExperimentPreview", () => {
  it("hides write entry in SceneStudio when demo mode or switch disabled", async () => {
    const demoStudio = mount(SceneStudio, {
      props: {
        project: { id: "P", experiments_enabled: true, shots: [{ clip_no: 1, scene_summary: "杯身", duration_sec: 4 }] } as WebProjectDetail,
        demo: true,
      },
    });
    await flushPromises();
    expect(demoStudio.find("[data-testid='studio-experiment-btn']").exists()).toBe(false);
    demoStudio.unmount();

    const offStudio = mount(SceneStudio, {
      props: {
        project: { id: "P", experiments_enabled: false, shots: [{ clip_no: 1, scene_summary: "杯身", duration_sec: 4 }] } as WebProjectDetail,
        demo: false,
      },
    });
    await flushPromises();
    expect(offStudio.find("[data-testid='studio-experiment-btn']").exists()).toBe(false);
    offStudio.unmount();
  });

  it("previews without creating, invalidates on edit, and sends exact preview_hash on confirm", async () => {
    const w = mount(ExperimentPreview, { props: { projectId: "P", branches, initialBranchId: "B1" } });
    await flushPromises();

    post.mockResolvedValueOnce({ data: previewPayload("a".repeat(64)) });
    await w.get("[data-testid='exp-preview-btn']").trigger("click");
    await flushPromises();
    expect(post).toHaveBeenCalledTimes(1);
    expect(post.mock.calls[0][0]).toContain("/experiments/preview");
    expect(w.get("[data-testid='exp-preview-result']").text()).toContain("估算边界");
    expect(w.find("[data-testid='exp-unknowns']").exists()).toBe(true);

    // Changing any input invalidates the current preview and demands re-preview!
    await w.get("[data-testid='exp-a-narration']").setValue("改过的新钩子？");
    await flushPromises();
    expect(w.find("[data-testid='exp-preview-result']").exists()).toBe(false);
    expect(w.find("[data-testid='exp-dirty-hint']").exists()).toBe(true);

    post.mockResolvedValueOnce({ data: previewPayload("b".repeat(64), "改过的新钩子？") });
    await w.get("[data-testid='exp-preview-btn']").trigger("click");
    await flushPromises();

    post.mockResolvedValueOnce({ data: { ...previewPayload("b".repeat(64)), id: "EXP1" } });
    await w.get("[data-testid='exp-confirm-btn']").trigger("click");
    await flushPromises();
    expect(post.mock.calls[2][0]).toMatch(/\/experiments$/);
    expect(post.mock.calls[2][1].preview_hash).toBe("b".repeat(64));
    expect(post.mock.calls[2][1].request_id).toBeTruthy();
    expect(w.emitted("created")?.[0]).toEqual(["EXP1"]);
    w.unmount();
  });

  it("ignores late preview responses after a newer selection starts", async () => {
    const w = mount(ExperimentPreview, { props: { projectId: "P", branches, initialBranchId: "B1" } });
    await flushPromises();

    let resolveFirst!: (val: unknown) => void;
    let resolveSecond!: (val: unknown) => void;
    post
      .mockImplementationOnce(() => new Promise((r) => (resolveFirst = r)))
      .mockImplementationOnce(() => new Promise((r) => (resolveSecond = r)));

    await w.get("[data-testid='exp-preview-btn']").trigger("click");
    await w.get("[data-testid='exp-a-narration']").setValue("最新钩子！");
    await flushPromises();
    await w.get("[data-testid='exp-preview-btn']").trigger("click");

    resolveSecond({ data: previewPayload("2".repeat(64), "最新钩子！") });
    await flushPromises();
    expect(w.get("[data-testid='exp-variant-A']").text()).toContain("最新钩子！");

    resolveFirst({ data: previewPayload("1".repeat(64), "过期旧钩子") });
    await flushPromises();
    expect(w.get("[data-testid='exp-variant-A']").text()).toContain("最新钩子！");
    expect(w.text()).not.toContain("过期旧钩子");
    w.unmount();
  });
});

describe("6a review", () => {
  const createPreview = async () => {
    const w = mount(ExperimentPreview, { props: { projectId: "P", branches, initialBranchId: "B1" } });
    await flushPromises();
    post.mockResolvedValueOnce({ data: previewPayload("d".repeat(64)) });
    await w.get("[data-testid='exp-preview-btn']").trigger("click");
    await flushPromises();
    return w;
  };
  it("retains the same confirmation id after a lost acknowledgement", async () => {
    const w = await createPreview();
    post
      .mockRejectedValueOnce(new Error("timeout after commit"))
      .mockResolvedValueOnce({ data: { ...previewPayload("d".repeat(64)), id: "EXP1" } });
    for (let i = 0; i < 2; i++) {
      await w.get("[data-testid='exp-confirm-btn']").trigger("click");
      await flushPromises();
    }
    const ids = post.mock.calls.slice(1).map((x) => x[1].request_id);
    expect(ids.length).toBe(2);
    expect(ids[1]).toBe(ids[0]);
    w.unmount();
  });
  it("never offers creation again when the POST succeeded but list refresh failed", async () => {
    const w = await createPreview();
    get.mockRejectedValueOnce(new Error("list timed out"));
    post.mockResolvedValueOnce({ data: { ...previewPayload("d".repeat(64)), id: "EXP1" } });
    await w.get("[data-testid='exp-confirm-btn']").trigger("click");
    await flushPromises();
    expect(w.find("[data-testid='exp-confirm-btn']").exists()).toBe(false);
    expect(w.emitted("created")?.length).toBe(1);
    w.unmount();
  });
  it("previous create response cannot clear a newer preview", async () => {
    const w = await createPreview();
    let finish!: (v: unknown) => void;
    post.mockImplementationOnce(() => new Promise((r) => (finish = r)));
    await w.get("[data-testid='exp-confirm-btn']").trigger("click");
    const text = w.get("[data-testid='exp-a-narration']");
    if (text.attributes("disabled") !== undefined) return;
    await text.setValue("新的预览");
    await flushPromises();
    post.mockResolvedValueOnce({ data: previewPayload("c".repeat(64), "新的预览") });
    await w.get("[data-testid='exp-preview-btn']").trigger("click");
    await flushPromises();
    expect(w.get("[data-testid='exp-variant-A']").text()).toContain("新的预览");
    finish({ data: { ...previewPayload("d".repeat(64)), id: "EXP1" } });
    await flushPromises();
    await w.get("[data-testid='exp-tab-new']").trigger("click");
    await flushPromises();
    expect(w.get("[data-testid='exp-variant-A']").text()).toContain("新的预览");
    w.unmount();
  });

  it("does not restore an already confirmed preview when a parallel preview resolves late", async () => {
    const w = await createPreview();
    try {
      const data = previewPayload("d".repeat(64));
      let finishCreate!: (r: unknown) => void;
      let finishPreview!: (r: unknown) => void;
      post.mockImplementationOnce(() => new Promise((r) => (finishCreate = r)));
      await w.get("[data-testid='exp-confirm-btn']").trigger("click");
      const preview = w.get("[data-testid='exp-preview-btn']");
      post.mockImplementationOnce(() => new Promise((r) => (finishPreview = r)));
      if (preview.attributes("disabled") === undefined) await preview.trigger("click");
      finishCreate({ data: { ...data, id: "EXP1" } });
      await flushPromises();
      if (finishPreview) finishPreview({ data });
      await flushPromises();
      await w.get("[data-testid='exp-tab-new']").trigger("click");
      await flushPromises();
      expect(w.emitted("created")?.length).toBe(1);
      expect(w.find("[data-testid='exp-confirm-btn']").exists()).toBe(false);
    } finally {
      w.unmount();
    }
  });

  it("does not show an old creation failure as an error on the new preview", async () => {
    const w = await createPreview();
    try {
      let fail!: (reason: unknown) => void;
      post.mockImplementationOnce(() => new Promise((_, reject) => (fail = reject)));
      await w.get("[data-testid='exp-confirm-btn']").trigger("click");
      const hook = w.get("[data-testid='exp-a-narration']");
      if (hook.attributes("disabled") !== undefined) {
        fail(new Error("request failed"));
        await flushPromises();
        return;
      }
      await hook.setValue("新钩子");
      await flushPromises();
      post.mockResolvedValueOnce({ data: previewPayload("c".repeat(64), "新钩子") });
      await w.get("[data-testid='exp-preview-btn']").trigger("click");
      await flushPromises();
      fail({ isAxiosError: true, response: { status: 409, data: { detail: "旧请求已过期" } } });
      await flushPromises();
      expect(w.get("[data-testid='exp-variant-A']").text()).toContain("新钩子");
      const err = w.find("[data-testid='exp-error']");
      expect(err.exists() ? err.text() : "").not.toBe("旧请求已过期");
    } finally {
      w.unmount();
    }
  });

  async function loseAckAfterEditing() {
    const w = await createPreview();
    const digest = "d".repeat(64);
    const hook = w.get("[data-testid='exp-a-narration']");
    const initial = (hook.element as HTMLTextAreaElement).value;
    let lose!: (err: Error) => void;
    post.mockImplementationOnce(() => new Promise((_, reject) => (lose = reject)));
    await w.get("[data-testid='exp-confirm-btn']").trigger("click");
    const firstPayload = post.mock.calls[1][1];
    await hook.setValue("另一版新钩子");
    await flushPromises();
    post.mockResolvedValueOnce({ data: previewPayload("c".repeat(64), "另一版新钩子") });
    await w.get("[data-testid='exp-preview-btn']").trigger("click");
    await flushPromises();
    lose(new Error("Network Error"));
    await flushPromises();
    expect(w.get("[data-testid='exp-variant-A']").text()).toContain("另一版新钩子");
    return { w, initial, firstPayload, digest };
  }

  it("does not claim failure when an earlier creation may already have committed", async () => {
    const { w } = await loseAckAfterEditing();
    try {
      expect(w.text()).not.toContain("上次提交未成功");
      expect(w.find("[data-testid='exp-error']").exists()).toBe(false);
    } finally {
      w.unmount();
    }
  });

  it("does not create a second request when returning to an unresolved confirmation", async () => {
    const { w, initial, firstPayload, digest } = await loseAckAfterEditing();
    try {
      await w.get("[data-testid='exp-a-narration']").setValue(initial);
      await flushPromises();
      post.mockResolvedValueOnce({ data: previewPayload(digest) });
      await w.get("[data-testid='exp-preview-btn']").trigger("click");
      await flushPromises();
      const confirm = w.find("[data-testid='exp-confirm-btn']");
      if (confirm.exists() && confirm.attributes("disabled") === undefined) {
        post.mockResolvedValueOnce({ data: { ...previewPayload(digest), id: "EXP1" } });
        await confirm.trigger("click");
        await flushPromises();
      }
      const attempts = post.mock.calls
        .map(([, payload]) => payload)
        .filter((x) => x?.request_id && x?.preview_hash === firstPayload.preview_hash);
      expect(attempts.length).toBeGreaterThan(0);
      for (const payload of attempts) expect(payload).toEqual(firstPayload);
    } finally {
      w.unmount();
    }
  });

  it("treats 500 as unresolved, keeps original request_id, and handles late success while viewing Y", async () => {
    const w = await createPreview();
    try {
      const digest = "d".repeat(64);
      const hook = w.get("[data-testid='exp-a-narration']");
      const initial = (hook.element as HTMLTextAreaElement).value;
      post.mockRejectedValueOnce({ isAxiosError: true, response: { status: 500, data: { detail: "gateway timeout" } } });
      await w.get("[data-testid='exp-confirm-btn']").trigger("click");
      await flushPromises();
      const firstPayload = post.mock.calls[1][1];
      expect(w.find("[data-testid='exp-unresolved-notice']").exists()).toBe(true);
      expect(w.find("[data-testid='exp-unresolved-active']").exists()).toBe(true);
      expect(w.find("[data-testid='exp-error']").exists()).toBe(false);

      // Edit to Y and preview Y — unresolved notice persists without overwriting Y.
      await hook.setValue("新钩子Y");
      await flushPromises();
      post.mockResolvedValueOnce({ data: previewPayload("e".repeat(64), "新钩子Y") });
      await w.get("[data-testid='exp-preview-btn']").trigger("click");
      await flushPromises();
      expect(w.get("[data-testid='exp-variant-A']").text()).toContain("新钩子Y");

      // Return to X and retry: exact same request_id is sent, and list 503 still keeps created experiment.
      await hook.setValue(initial);
      await flushPromises();
      post.mockResolvedValueOnce({ data: previewPayload(digest) });
      await w.get("[data-testid='exp-preview-btn']").trigger("click");
      await flushPromises();
      post.mockResolvedValueOnce({ data: { ...previewPayload(digest), id: "EXP-R3" } });
      get.mockRejectedValueOnce({ isAxiosError: true, response: { status: 503, data: { detail: "list down" } } });
      await w.get("[data-testid='exp-confirm-btn']").trigger("click");
      await flushPromises();
      const retryPayload = post.mock.calls.find((c, i) => i > 1 && c[1]?.request_id)?.[1];
      expect(retryPayload).toEqual(firstPayload);
      expect(w.find("[data-testid='exp-unresolved-notice']").exists()).toBe(false);
      expect(w.emitted("created")?.length).toBe(1);
      expect(w.get("[data-testid='exp-list-error']").text()).toContain("list down");
    } finally {
      w.unmount();
    }
  });

  it("clears unresolved state on definite 409 and allows a fresh request_id afterwards", async () => {
    const w = await createPreview();
    try {
      const digest = "d".repeat(64);
      const hook = w.get("[data-testid='exp-a-narration']");
      const initial = (hook.element as HTMLTextAreaElement).value;
      let rejectOld!: (err: unknown) => void;
      post.mockImplementationOnce(() => new Promise((_, reject) => (rejectOld = reject)));
      await w.get("[data-testid='exp-confirm-btn']").trigger("click");
      const firstId = post.mock.calls[1][1].request_id;
      await hook.setValue("新钩子Z");
      await flushPromises();
      post.mockResolvedValueOnce({ data: previewPayload("f".repeat(64), "新钩子Z") });
      await w.get("[data-testid='exp-preview-btn']").trigger("click");
      await flushPromises();
      rejectOld({ isAxiosError: true, response: { status: 409, data: { detail: "冲突已拒绝" } } });
      await flushPromises();
      expect(w.find("[data-testid='exp-unresolved-notice']").exists()).toBe(false);
      expect(w.get("[data-testid='exp-stale-error']").text()).toContain("上次提交未成功");

      await hook.setValue(initial);
      await flushPromises();
      post.mockResolvedValueOnce({ data: previewPayload(digest) });
      await w.get("[data-testid='exp-preview-btn']").trigger("click");
      await flushPromises();
      post.mockResolvedValueOnce({ data: { ...previewPayload(digest), id: "EXP-NEW" } });
      await w.get("[data-testid='exp-confirm-btn']").trigger("click");
      await flushPromises();
      const secondId = post.mock.calls[post.mock.calls.length - 1][1].request_id;
      expect(secondId).not.toBe(firstId);
    } finally {
      w.unmount();
    }
  });

  it("retains Y when an earlier X confirmation succeeds late", async () => {
    const w = await createPreview();
    try {
      const digest = "d".repeat(64);
      let finishOld!: (res: unknown) => void;
      post.mockImplementationOnce(() => new Promise((resolve) => (finishOld = resolve)));
      await w.get("[data-testid='exp-confirm-btn']").trigger("click");
      await w.get("[data-testid='exp-a-narration']").setValue("保留的新钩子");
      await flushPromises();
      post.mockResolvedValueOnce({ data: previewPayload("1".repeat(64), "保留的新钩子") });
      await w.get("[data-testid='exp-preview-btn']").trigger("click");
      await flushPromises();
      finishOld({ data: { ...previewPayload(digest), id: "EXP-LATE", name: "晚到实验" } });
      await flushPromises();
      expect(w.get("[data-testid='exp-variant-A']").text()).toContain("保留的新钩子");
      expect(w.get("[data-testid='exp-notice']").text()).toContain("晚到实验");
      expect(w.emitted("created")?.length).toBe(1);
    } finally {
      w.unmount();
    }
  });

  it("preserves unresolved confirmation when the experiment dialog is closed and reopened in SceneStudio", async () => {
    const project = { id: "P", experiments_enabled: true, shots: [{ clip_no: 1, scene_summary: "杯身", duration_sec: 4 }] } as WebProjectDetail;
    get.mockResolvedValueOnce({ data: { branches, history: [] } });
    get.mockResolvedValueOnce({ data: { ...demoSnapshot(project), branch_id: "B1", revision: 2 } });
    const w = mount(SceneStudio, {
      props: {
        project,
        demo: false,
      },
    });
    const button = (id: string) => w.get("[data-testid='" + id + "']");
    const digest = "b".repeat(64);
    const showPreview = async () => {
      await button("studio-experiment-btn").trigger("click");
      await flushPromises();
      post.mockResolvedValueOnce({ data: previewPayload(digest) });
      await button("exp-preview-btn").trigger("click");
      await flushPromises();
    };
    try {
      await flushPromises();
      await showPreview();
      post.mockRejectedValueOnce(new Error("acknowledgement lost"));
      await button("exp-confirm-btn").trigger("click");
      await flushPromises();
      expect(w.find("[data-testid='exp-unresolved-notice']").exists()).toBe(true);
      const original = post.mock.calls[1][1];
      await button("exp-close-btn").trigger("click");
      await flushPromises();
      await showPreview();
      const confirm = w.find("[data-testid='exp-confirm-btn']");
      if (confirm.exists() && confirm.attributes("disabled") === undefined) {
        post.mockResolvedValueOnce({ data: { ...previewPayload(digest), id: "EXP1" } });
        await confirm.trigger("click");
        await flushPromises();
      }
      const attempts = post.mock.calls.map(([, payload]) => payload)
        .filter((x) => x?.request_id && x?.preview_hash === digest);
      expect(attempts.length).toBeGreaterThan(0);
      for (const payload of attempts) expect(payload).toEqual(original);
    } finally {
      w.unmount();
    }
  });

  it("shows a list error and preserves the unresolved request when verification GET fails", async () => {
    const w = await createPreview();
    try {
      post.mockRejectedValueOnce(new Error("acknowledgement lost"));
      await w.get("[data-testid='exp-confirm-btn']").trigger("click");
      await flushPromises();
      get.mockRejectedValueOnce(new Error("verification list unavailable"));
      await w.get("[data-testid='exp-unresolved-notice'] button").trigger("click");
      await flushPromises();
      expect(w.find("[data-testid='exp-unresolved-notice']").exists()).toBe(true);
      expect(w.find("[data-testid='exp-list-error']").exists()).toBe(true);
      expect(w.get("[data-testid='exp-list-error']").text()).toContain("verification list unavailable");
      expect(post.mock.calls.filter(([, payload]) => payload?.request_id)).toHaveLength(1);
    } finally {
      w.unmount();
    }
  });

  it("preserves in-flight confirmation across close/reopen and recovers on late failure or success", async () => {
    const project = { id: "P", experiments_enabled: true, shots: [{ clip_no: 1, scene_summary: "杯身", duration_sec: 4 }] } as WebProjectDetail;
    get.mockResolvedValueOnce({ data: { branches, history: [] } });
    get.mockResolvedValueOnce({ data: { ...demoSnapshot(project), branch_id: "B1", revision: 2 } });
    const w = mount(SceneStudio, { props: { project, demo: false } });
    const button = (id: string) => w.get("[data-testid='" + id + "']");
    const digest = "b".repeat(64);
    try {
      await flushPromises();
      await button("studio-experiment-btn").trigger("click");
      await flushPromises();
      post.mockResolvedValueOnce({ data: previewPayload(digest) });
      await button("exp-preview-btn").trigger("click");
      await flushPromises();

      let failInFlight!: (err: unknown) => void;
      post.mockImplementationOnce(() => new Promise((_, reject) => (failInFlight = reject)));
      await button("exp-confirm-btn").trigger("click");
      const firstReq = post.mock.calls[1][1];
      // Close BEFORE POST settles, then network fails while dialog is closed!
      await button("exp-close-btn").trigger("click");
      await flushPromises();
      failInFlight(new Error("timeout while closed"));
      await flushPromises();

      // Reopen dialog: unresolved notice shows immediately even before re-previewing.
      await button("studio-experiment-btn").trigger("click");
      await flushPromises();
      expect(w.find("[data-testid='exp-unresolved-notice']").exists()).toBe(true);
      post.mockResolvedValueOnce({ data: previewPayload(digest) });
      await button("exp-preview-btn").trigger("click");
      await flushPromises();
      expect(w.find("[data-testid='exp-unresolved-active']").exists()).toBe(true);
      post.mockResolvedValueOnce({ data: { ...previewPayload(digest), id: "EXP-REC" } });
      await button("exp-confirm-btn").trigger("click");
      await flushPromises();
      const retryReq = post.mock.calls[post.mock.calls.length - 1][1];
      expect(retryReq).toEqual(firstReq);
    } finally {
      w.unmount();
    }
  });

  it("verifies list recovery only by exact request_id and never guesses by preview_hash", async () => {
    const w = await createPreview();
    try {
      const digest = "d".repeat(64);
      post.mockRejectedValueOnce(new Error("acknowledgement lost"));
      await w.get("[data-testid='exp-confirm-btn']").trigger("click");
      await flushPromises();
      const firstId = post.mock.calls[1][1].request_id;

      // 1) Verify GET returns 503 -> keeps unresolved notice & shows list error.
      get.mockRejectedValueOnce(new Error("503 down"));
      await w.get("[data-testid='exp-unresolved-notice'] button").trigger("click");
      await flushPromises();
      expect(w.find("[data-testid='exp-unresolved-notice']").exists()).toBe(true);
      expect(w.get("[data-testid='exp-list-error']").text()).toContain("本次核对失败");

      // 2) Retry GET returns another experiment with SAME preview_hash but DIFFERENT request_id -> must NOT clear!
      get.mockResolvedValueOnce({
        data: { experiments: [{ ...previewPayload(digest), id: "OTHER", request_id: "different-req-id" }] },
      });
      await w.get("[data-testid='exp-list-error'] button").trigger("click");
      await flushPromises();
      expect(w.find("[data-testid='exp-list-error']").exists()).toBe(false);
      expect(w.find("[data-testid='exp-unresolved-notice']").exists()).toBe(true);

      // 3) Verify GET returns matching request_id -> clears unresolved notice cleanly without reposting!
      get.mockResolvedValueOnce({
        data: { experiments: [{ ...previewPayload(digest), id: "MINE", request_id: firstId }] },
      });
      await w.get("[data-testid='exp-unresolved-notice'] button").trigger("click");
      await flushPromises();
      expect(w.find("[data-testid='exp-unresolved-notice']").exists()).toBe(false);
      expect(post.mock.calls.filter(([, payload]) => payload?.request_id)).toHaveLength(1);
    } finally {
      w.unmount();
    }
  });

  it("ignores out-of-order list GET responses and isolates pending confirms across scopes", async () => {
    const sharedMap = new Map();
    const wA = mount(ExperimentPreview, {
      props: {
        projectId: "PA",
        workspaceId: "W1",
        actorId: "U1",
        branches,
        initialBranchId: "B1",
        pendingConfirms: sharedMap,
      },
    });
    const wB = mount(ExperimentPreview, {
      props: {
        projectId: "PB",
        workspaceId: "W2",
        actorId: "U2",
        branches,
        initialBranchId: "B1",
        pendingConfirms: sharedMap,
      },
    });
    try {
      await flushPromises();
      const digest = "d".repeat(64);
      post.mockResolvedValueOnce({ data: previewPayload(digest) });
      await wA.get("[data-testid='exp-preview-btn']").trigger("click");
      await flushPromises();
      post.mockRejectedValueOnce(new Error("lost PA"));
      await wA.get("[data-testid='exp-confirm-btn']").trigger("click");
      await flushPromises();
      expect(wA.find("[data-testid='exp-unresolved-notice']").exists()).toBe(true);

      // Different workspace/actor/project sharing the same map must NOT inherit PA's unresolved state.
      post.mockResolvedValueOnce({ data: previewPayload(digest) });
      await wB.get("[data-testid='exp-preview-btn']").trigger("click");
      await flushPromises();
      expect(wB.find("[data-testid='exp-unresolved-notice']").exists()).toBe(false);
      expect(wB.find("[data-testid='exp-unresolved-active']").exists()).toBe(false);

      // Out-of-order list GETs on wA: slow older GET must NOT overwrite faster newer GET.
      let resolveOld!: (v: unknown) => void;
      get.mockImplementationOnce(() => new Promise((r) => (resolveOld = r)));
      await wA.get("[data-testid='exp-unresolved-notice'] button").trigger("click");
      get.mockResolvedValueOnce({
        data: { experiments: [{ ...previewPayload("f".repeat(64)), id: "NEWEST", name: "最新列表" }] },
      });
      await wA.get("[data-testid='exp-unresolved-notice'] button").trigger("click");
      await flushPromises();
      resolveOld({
        data: { experiments: [{ ...previewPayload("e".repeat(64)), id: "STALE", name: "过期列表" }] },
      });
      await flushPromises();
      expect(wA.text()).toContain("最新列表");
      expect(wA.text()).not.toContain("过期列表");
    } finally {
      wA.unmount();
      wB.unmount();
    }
  });

  it("never rotates the retry ID when the prior dialog completes while its replacement is open", async () => {
    const project = { id: "P", experiments_enabled: true, shots: [{ clip_no: 1, scene_summary: "杯身", duration_sec: 4 }] } as WebProjectDetail;
    const index = { data: { branches, history: [] } };
    const current = { data: { ...demoSnapshot(project), branch_id: "B1", revision: 2 } };
    get.mockResolvedValueOnce(index).mockResolvedValueOnce(current);
    const w = mount(SceneStudio, { props: { project, demo: false } });
    const button = (id: string) => w.get("[data-testid='" + id + "']");
    const digest = "a".repeat(64);
    const reopenAndPreview = async () => {
      await button("studio-experiment-btn").trigger("click");
      await flushPromises();
      post.mockResolvedValueOnce({ data: previewPayload(digest) });
      await button("exp-preview-btn").trigger("click");
      await flushPromises();
    };
    try {
      await flushPromises();
      await reopenAndPreview();
      let finish!: (response: unknown) => void;
      post.mockImplementationOnce(() => new Promise((resolve) => (finish = resolve)));
      await button("exp-confirm-btn").trigger("click");
      const original = post.mock.calls[1][1];
      await button("exp-close-btn").trigger("click");
      await flushPromises();
      await reopenAndPreview();
      const saved = { ...previewPayload(digest), id: "EXPDONE", request_id: original.request_id };
      get.mockImplementation(async (url: string) => {
        if (url.endsWith("/experiments")) return { data: { experiments: [saved] } };
        if (url.endsWith("/branches/B1/studio")) return current;
        return index;
      });
      finish({ data: saved });
      await flushPromises();
      const retry = w.find("[data-testid='exp-confirm-btn']");
      if (retry.exists() && retry.attributes("disabled") === undefined) {
        post.mockResolvedValueOnce({ data: saved });
        await retry.trigger("click");
        await flushPromises();
      }
      const attempts = post.mock.calls.map(([, p]) => p).filter(p => p.request_id && p.preview_hash === digest);
      expect(attempts.length).toBeGreaterThan(0);
      for (const attempt of attempts) expect(attempt).toEqual(original);
      expect(w.find("[data-testid='exp-unresolved-notice']").exists()).toBe(false);
    } finally {
      w.unmount();
    }
  });

  it.each([false, true])("consumes X on exact GET verification without rearming its create button (503 first: %s)", async (failFirst) => {
    const w = await createPreview();
    try {
      const digest = "d".repeat(64);
      post.mockRejectedValueOnce(new Error("lost acknowledgement after commit"));
      await w.get("[data-testid='exp-confirm-btn']").trigger("click");
      await flushPromises();
      const original = post.mock.calls[1][1];
      const mine = { ...previewPayload(digest), id: "EXPMINE", request_id: original.request_id };
      const other = { ...mine, id: "EXPOPT", request_id: "unrelated" };
      if (failFirst) {
        get.mockRejectedValueOnce(new Error("503 down"));
        await w.get("[data-testid='exp-unresolved-notice'] button").trigger("click");
        await flushPromises();
      }
      get.mockResolvedValueOnce({ data: { experiments: [other, mine] } });
      const sel = failFirst ? "exp-list-error" : "exp-unresolved-notice";
      await w.get("[data-testid='" + sel + "'] button").trigger("click");
      await flushPromises();
      expect(w.find("[data-testid='exp-unresolved-notice']").exists()).toBe(false);
      expect(post.mock.calls.filter(([, p]) => p.request_id)).toHaveLength(1);
      await w.get("[data-testid='exp-tab-new']").trigger("click");
      await flushPromises();
      const oldConfirm = w.find("[data-testid='exp-confirm-btn']");
      expect(oldConfirm.exists() && oldConfirm.attributes("disabled") === undefined).toBe(false);
    } finally {
      w.unmount();
    }
  });

  it("keeps the unrelated preview Y when verification finds X", async () => {
    const { w, firstPayload, digest } = await loseAckAfterEditing();
    try {
      const mine = { ...previewPayload(digest), id: "EXPX", request_id: firstPayload.request_id };
      get.mockResolvedValueOnce({ data: { experiments: [mine] } });
      await w.get("[data-testid='exp-unresolved-notice'] button").trigger("click");
      await flushPromises();
      await w.get("[data-testid='exp-tab-new']").trigger("click");
      await flushPromises();
      expect(w.get("[data-testid='exp-variant-A']").text()).toContain("另一版新钩子");
      expect(w.get("[data-testid='exp-confirm-btn']").attributes("disabled")).toBeUndefined();
      expect(post.mock.calls.filter(([, p]) => p.request_id)).toHaveLength(1);
    } finally {
      w.unmount();
    }
  });

  it("ignores late POST failure or success after GET verification already consumed X", async () => {
    const project = { id: "P", experiments_enabled: true, shots: [{ clip_no: 1, scene_summary: "杯身", duration_sec: 4 }] } as WebProjectDetail;
    const index = { data: { branches, history: [] } };
    const current = { data: { ...demoSnapshot(project), branch_id: "B1", revision: 2 } };
    get.mockResolvedValueOnce(index).mockResolvedValueOnce(current);
    const w = mount(SceneStudio, { props: { project, demo: false } });
    const button = (id: string) => w.get("[data-testid='" + id + "']");
    const digest = "c".repeat(64);
    try {
      await flushPromises();
      await button("studio-experiment-btn").trigger("click");
      await flushPromises();
      post.mockResolvedValueOnce({ data: previewPayload(digest) });
      await button("exp-preview-btn").trigger("click");
      await flushPromises();

      let failLatePost!: (err: unknown) => void;
      post.mockImplementationOnce(() => new Promise((_, reject) => (failLatePost = reject)));
      await button("exp-confirm-btn").trigger("click");
      const original = post.mock.calls[1][1];
      const mine = { ...previewPayload(digest), id: "EXPGETFIRST", request_id: original.request_id };

      // Close & reopen while POST is still in flight; GET hits X FIRST!
      await button("exp-close-btn").trigger("click");
      await flushPromises();
      let studioLoads = 0;
      get.mockImplementation(async (url: string) => {
        if (url.endsWith("/experiments")) return { data: { experiments: [mine] } };
        if (url.endsWith("/branches/B1/studio")) {
          studioLoads++;
          return current;
        }
        return index;
      });
      await button("studio-experiment-btn").trigger("click");
      await flushPromises();
      expect(studioLoads).toBe(1);
      expect(w.find("[data-testid='exp-unresolved-notice']").exists()).toBe(false);

      // Now late POST fails with network error -> MUST NOT reopen unresolved notice or show errors!
      failLatePost(new Error("late network error after GET verified"));
      await flushPromises();
      expect(w.find("[data-testid='exp-unresolved-notice']").exists()).toBe(false);
      expect(w.find("[data-testid='exp-error']").exists()).toBe(false);
      expect(w.find("[data-testid='exp-stale-error']").exists()).toBe(false);
      expect(studioLoads).toBe(1);
    } finally {
      w.unmount();
    }
  });

  it("refreshes SceneStudio branch exactly once when old dialog completes while reopened dialog views X", async () => {
    const project = { id: "P", experiments_enabled: true, shots: [{ clip_no: 1, scene_summary: "杯身", duration_sec: 4 }] } as WebProjectDetail;
    const index = { data: { branches, history: [] } };
    const current = { data: { ...demoSnapshot(project), branch_id: "B1", revision: 2 } };
    get.mockResolvedValueOnce(index).mockResolvedValueOnce(current);
    const w = mount(SceneStudio, { props: { project, demo: false } });
    const button = (id: string) => w.get("[data-testid='" + id + "']");
    const digest = "f".repeat(64);
    try {
      await flushPromises();
      await button("studio-experiment-btn").trigger("click");
      await flushPromises();
      post.mockResolvedValueOnce({ data: previewPayload(digest) });
      await button("exp-preview-btn").trigger("click");
      await flushPromises();

      let finish!: (res: unknown) => void;
      post.mockImplementationOnce(() => new Promise((resolve) => (finish = resolve)));
      await button("exp-confirm-btn").trigger("click");
      const original = post.mock.calls[1][1];
      await button("exp-close-btn").trigger("click");
      await flushPromises();
      await button("studio-experiment-btn").trigger("click");
      await flushPromises();
      post.mockResolvedValueOnce({ data: previewPayload(digest) });
      await button("exp-preview-btn").trigger("click");
      await flushPromises();

      let studioLoads = 0;
      const saved = { ...previewPayload(digest), id: "EXPONCE", request_id: original.request_id, name: "只刷新一次" };
      get.mockImplementation(async (url: string) => {
        if (url.endsWith("/experiments")) return { data: { experiments: [saved] } };
        if (url.endsWith("/branches/B1/studio")) {
          studioLoads++;
          return current;
        }
        return index;
      });
      finish({ data: saved });
      await flushPromises();
      expect(studioLoads).toBe(1);
      expect(w.find("[data-testid='exp-confirm-btn']").exists()).toBe(false);
      expect(w.get("[data-testid='exp-tab-list']").classes()).toContain("active");
      expect(w.text()).toContain("只刷新一次");
    } finally {
      w.unmount();
    }
  });

  it("allows a fresh identical experiment R2 after R1 completes and late R1 never deletes R2", async () => {
    const project = { id: "P", experiments_enabled: true, shots: [{ clip_no: 1, scene_summary: "杯身", duration_sec: 4 }] } as WebProjectDetail;
    const index = { data: { branches, history: [] } };
    const current = { data: { ...demoSnapshot(project), branch_id: "B1", revision: 2 } };
    get.mockResolvedValueOnce(index).mockResolvedValueOnce(current);
    const w = mount(SceneStudio, { props: { project, demo: false } });
    const button = (id: string) => w.get("[data-testid='" + id + "']");
    const digest = "d".repeat(64);
    try {
      await flushPromises();
      await button("studio-experiment-btn").trigger("click");
      await flushPromises();
      post.mockResolvedValueOnce({ data: previewPayload(digest) });
      await button("exp-preview-btn").trigger("click");
      await flushPromises();

      // Round 1: POST R1 hangs in-flight; close & reopen and GET hits R1 -> R1 is verified & consumed!
      let rejectR1!: (err: unknown) => void;
      post.mockImplementationOnce(() => new Promise((_, reject) => (rejectR1 = reject)));
      await button("exp-confirm-btn").trigger("click");
      const r1Payload = post.mock.calls[1][1];
      const exp1 = { ...previewPayload(digest), id: "EXP-R1", request_id: r1Payload.request_id };
      await button("exp-close-btn").trigger("click");
      await flushPromises();
      get.mockImplementation(async (url: string) => {
        if (url.endsWith("/experiments")) return { data: { experiments: [exp1] } };
        if (url.endsWith("/branches/B1/studio")) return current;
        return index;
      });
      await button("studio-experiment-btn").trigger("click");
      await flushPromises();
      expect(w.find("[data-testid='exp-unresolved-notice']").exists()).toBe(false);

      // Round 2: user intentionally previews & submits same content -> gets brand-new request_id R2.
      post.mockResolvedValueOnce({ data: previewPayload(digest) });
      await button("exp-preview-btn").trigger("click");
      await flushPromises();
      let rejectR2!: (err: unknown) => void;
      post.mockImplementationOnce(() => new Promise((_, reject) => (rejectR2 = reject)));
      await button("exp-confirm-btn").trigger("click");
      const r2Payload = post.mock.calls[post.mock.calls.length - 1][1];
      expect(r2Payload.request_id).not.toBe(r1Payload.request_id);

      // Late R1 rejection arrives while R2 is active -> MUST NOT delete or disturb R2!
      rejectR1(new Error("late R1 failure"));
      await flushPromises();
      expect(w.find("[data-testid='exp-error']").exists()).toBe(false);
      expect(w.find("[data-testid='exp-unresolved-notice']").exists()).toBe(false);

      // R2 becomes unresolved cleanly and retries with R2's own ID (not R1's).
      rejectR2(new Error("R2 ack lost"));
      await flushPromises();
      expect(w.find("[data-testid='exp-unresolved-active']").exists()).toBe(true);
      post.mockResolvedValueOnce({ data: { ...previewPayload(digest), id: "EXP-R2", request_id: r2Payload.request_id } });
      await button("exp-confirm-btn").trigger("click");
      await flushPromises();
      const retryR2 = post.mock.calls[post.mock.calls.length - 1][1];
      expect(retryR2).toEqual(r2Payload);
    } finally {
      w.unmount();
    }
  });

  it("never generates a new UUID when clicking retry after pending record vanished", async () => {
    const sharedMap = new Map();
    const w = mount(ExperimentPreview, {
      props: { projectId: "P", workspaceId: "W1", actorId: "U1", branches, initialBranchId: "B1", pendingConfirms: sharedMap },
    });
    const digest = "e".repeat(64);
    try {
      await flushPromises();
      post.mockResolvedValueOnce({ data: previewPayload(digest) });
      await w.get("[data-testid='exp-preview-btn']").trigger("click");
      await flushPromises();
      post.mockRejectedValueOnce(new Error("ack lost"));
      await w.get("[data-testid='exp-confirm-btn']").trigger("click");
      await flushPromises();
      expect(w.find("[data-testid='exp-unresolved-active']").exists()).toBe(true);

      // Simulate record removed externally before Vue DOM update (click race).
      sharedMap.clear();
      get.mockResolvedValueOnce({ data: { experiments: [] } });
      await w.get("[data-testid='exp-confirm-btn']").trigger("click");
      await flushPromises();

      // MUST NOT have sent a second POST with a new UUID!
      const createCalls = post.mock.calls.filter(([, p]) => p?.request_id);
      expect(createCalls).toHaveLength(1);
    } finally {
      w.unmount();
    }
  });

  // Stage 6a, review 6. Hold a response until AFTER the other request has settled.
  const r6hash = "d".repeat(64);
  const defer6 = () => {
    let resolve!: (v: unknown) => void;
    const promise = new Promise<unknown>((done) => (resolve = done));
    return { promise, resolve };
  };
  const open6 = async (shared: Map<string, import("@/components/canvas2/experimentPending").PendingExperimentConfirm>) => {
    const w = mount(ExperimentPreview, {
      props: { projectId: "P", branches, initialBranchId: "B1", pendingConfirms: shared },
    });
    await flushPromises();
    return w;
  };
  const el6 = (w: Awaited<ReturnType<typeof open6>>, id: string) => w.get("[data-testid='exp-" + id + "']");
  const start6 = async () => {
    const shared = new Map<string, import("@/components/canvas2/experimentPending").PendingExperimentConfirm>();
    const old = await open6(shared);
    post.mockResolvedValueOnce({ data: previewPayload(r6hash) });
    await el6(old, "preview-btn").trigger("click");
    await flushPromises();
    const prev = defer6();
    post.mockReturnValueOnce(prev.promise);
    await el6(old, "confirm-btn").trigger("click");
    const saved = { ...previewPayload(r6hash), id: "SAVED-X", request_id: post.mock.calls[1][1].request_id };
    old.unmount();
    const w = await open6(shared);
    return { w, prev, saved };
  };

  it.each(["X", "Y"])("handles late preview %s started before the prior dialog's POST succeeded", async (arm) => {
    const { w, prev, saved } = await start6();
    try {
      if (arm === "Y") await el6(w, "a-narration").setValue("另一版新钩子");
      const late = defer6();
      post.mockReturnValueOnce(late.promise);
      await el6(w, "preview-btn").trigger("click");
      await flushPromises();
      expect(post.mock.calls[2][0]).toMatch(/experiments\/preview$/);
      get.mockResolvedValue({ data: { experiments: [saved] } });
      prev.resolve({ data: saved });
      await flushPromises();
      late.resolve({ data: arm === "X" ? previewPayload(r6hash) : previewPayload("e".repeat(64), "另一版新钩子") });
      await flushPromises();
      await el6(w, "tab-new").trigger("click");
      const btn = w.find("[data-testid='exp-confirm-btn']");
      expect(btn.exists() && btn.attributes("disabled") === undefined).toBe(arm === "Y");
      if (arm === "Y") expect(el6(w, "variant-A").text()).toContain("另一版新钩子");
      expect(post.mock.calls.filter(([, body]) => body.request_id)).toHaveLength(1);
    } finally {
      w.unmount();
    }
  });

  it.each(["X", "Y"])("reconciles late preview %s after GET already found the exact saved request", async (arm) => {
    const w = await createPreview();
    try {
      post.mockRejectedValueOnce(new Error("ack lost"));
      await el6(w, "confirm-btn").trigger("click");
      await flushPromises();
      const saved = { ...previewPayload(r6hash), id: "SAVED-X", request_id: post.mock.calls[1][1].request_id };
      await el6(w, "a-narration").setValue("另一版新钩子");
      if (arm === "X") await el6(w, "a-narration").setValue("手冲总发苦？");
      const late = defer6();
      post.mockReturnValueOnce(late.promise);
      await el6(w, "preview-btn").trigger("click");
      await flushPromises();
      expect(post.mock.calls[2][0]).toMatch(/experiments\/preview$/);
      get.mockResolvedValue({ data: { experiments: [saved] } });
      await el6(w, "unresolved-notice").get("button").trigger("click");
      await flushPromises();
      expect(w.get(".exp-detail code").text()).toBe(saved.id);
      late.resolve({ data: arm === "X" ? previewPayload(r6hash) : previewPayload("e".repeat(64), "另一版新钩子") });
      await flushPromises();
      await el6(w, "tab-new").trigger("click");
      const btn = w.find("[data-testid='exp-confirm-btn']");
      expect(btn.exists() && btn.attributes("disabled") === undefined).toBe(arm === "Y");
      if (arm === "Y") expect(el6(w, "variant-A").text()).toContain("另一版新钩子");
    } finally {
      w.unmount();
    }
  });

  it("keeps the current X selected when the same GET also reconciles pending Y", async () => {
    const w = await createPreview();
    try {
      post.mockRejectedValueOnce(new Error("ack X lost"));
      await el6(w, "confirm-btn").trigger("click");
      await flushPromises();
      const x = { ...previewPayload(r6hash), id: "X-SAVED", request_id: post.mock.calls[1][1].request_id };
      await el6(w, "a-narration").setValue("另一版新钩子");
      post.mockResolvedValueOnce({ data: previewPayload("e".repeat(64), "另一版新钩子") });
      await el6(w, "preview-btn").trigger("click");
      await flushPromises();
      post.mockRejectedValueOnce(new Error("ack Y lost"));
      await el6(w, "confirm-btn").trigger("click");
      await flushPromises();
      const y = { ...previewPayload("e".repeat(64), "另一版新钩子"), id: "Y-SAVED", request_id: post.mock.calls[3][1].request_id };
      await el6(w, "a-narration").setValue("手冲总发苦？");
      post.mockResolvedValueOnce({ data: previewPayload(r6hash) });
      await el6(w, "preview-btn").trigger("click");
      await flushPromises();
      expect(el6(w, "confirm-btn").text()).toContain("原请求 ID");
      get.mockResolvedValue({ data: { experiments: [y, x] } });
      await el6(w, "unresolved-notice").get("button").trigger("click");
      await flushPromises();
      expect(w.findAll(".exp-item")).toHaveLength(2);
      expect(w.get(".exp-detail code").text()).toBe(x.id);
    } finally {
      w.unmount();
    }
  });

  it("keeps the background success in the list if a pre-commit GET arrives later", async () => {
    const { w, prev, saved } = await start6();
    try {
      post.mockResolvedValueOnce({ data: previewPayload(r6hash) });
      await el6(w, "preview-btn").trigger("click");
      await flushPromises();
      const slow = defer6();
      get.mockReturnValueOnce(slow.promise).mockResolvedValue({ data: { experiments: [saved] } });
      await el6(w, "unresolved-notice").get("button").trigger("click");
      await flushPromises();
      prev.resolve({ data: saved });
      await flushPromises();
      expect(w.get(".exp-detail code").text()).toBe(saved.id);
      slow.resolve({ data: { experiments: [] } });
      await flushPromises();
      expect(w.findAll(".exp-item")).toHaveLength(1);
      expect(w.get(".exp-detail code").text()).toBe(saved.id);
    } finally {
      w.unmount();
    }
  });

  it("does not claim a new preview was retained after a single normal confirmation", async () => {
    const w = await createPreview();
    try {
      post.mockResolvedValueOnce({ data: { ...previewPayload(r6hash), id: "X-SAVED" } });
      await el6(w, "confirm-btn").trigger("click");
      await flushPromises();
      expect(w.find("[data-testid='exp-preview-result']").exists()).toBe(false);
      expect(el6(w, "notice").text()).not.toContain("新预览已保留");
    } finally {
      w.unmount();
    }
  });

  it.each([["X", "Y"], ["Y", "X"]])("selects intended Y when batch GET returns [%s, %s]", async (first, second) => {
    const w = await createPreview();
    try {
      post.mockRejectedValueOnce(new Error("ack X lost"));
      await el6(w, "confirm-btn").trigger("click");
      await flushPromises();
      const x = { ...previewPayload(r6hash), id: "X-BATCH", name: "实验X", request_id: post.mock.calls[1][1].request_id };

      await el6(w, "a-narration").setValue("另一版新钩子");
      post.mockResolvedValueOnce({ data: previewPayload("e".repeat(64), "另一版新钩子") });
      await el6(w, "preview-btn").trigger("click");
      await flushPromises();
      post.mockRejectedValueOnce(new Error("ack Y lost"));
      await el6(w, "confirm-btn").trigger("click");
      await flushPromises();
      const y = { ...previewPayload("e".repeat(64), "另一版新钩子"), id: "Y-BATCH", name: "实验Y", request_id: post.mock.calls[3][1].request_id };
      expect(el6(w, "confirm-btn").text()).toContain("原请求 ID");

      const ordered = first === "X" ? [x, y] : [y, x];
      expect(ordered[0].id).toBe(first + "-BATCH");
      expect(ordered[1].id).toBe(second + "-BATCH");
      get.mockResolvedValue({ data: { experiments: ordered } });
      await el6(w, "unresolved-notice").get("button").trigger("click");
      await flushPromises();
      expect(w.findAll(".exp-item")).toHaveLength(2);
      expect(w.get(".exp-item.active").text()).toContain("实验Y");
      expect(w.get(".exp-detail code").text()).toBe(y.id);
    } finally {
      w.unmount();
    }
  });

  it("keeps merged background success visible even if stale-snapshot follow-up GET returns 503", async () => {
    const { w, prev, saved } = await start6();
    try {
      post.mockResolvedValueOnce({ data: previewPayload(r6hash) });
      await el6(w, "preview-btn").trigger("click");
      await flushPromises();
      const slow = defer6();
      let expCalls = 0;
      get.mockImplementation(async (url: string) => {
        if (url.endsWith("/batches")) return { data: { batches: [] } };
        expCalls++;
        if (expCalls === 1) return slow.promise;
        throw new Error("re-fetch 503");
      });
      await el6(w, "unresolved-notice").get("button").trigger("click");
      await flushPromises();
      prev.resolve({ data: saved });
      await flushPromises();
      slow.resolve({ data: { experiments: [] } });
      await flushPromises();
      expect(w.findAll(".exp-item")).toHaveLength(1);
      expect(w.get(".exp-detail code").text()).toBe(saved.id);
      expect(w.get("[data-testid='exp-list-error']").text()).toContain("re-fetch 503");
    } finally {
      w.unmount();
    }
  });

  it("emits created exactly once on normal single confirmation with accurate notice copy", async () => {
    const w = await createPreview();
    try {
      post.mockResolvedValueOnce({ data: { ...previewPayload(r6hash), id: "ONE-SHOT", name: "单次实验" } });
      await el6(w, "confirm-btn").trigger("click");
      await flushPromises();
      expect(w.emitted("created")).toHaveLength(1);
      expect(el6(w, "notice").text()).toContain("已创建实验「单次实验」");
      expect(el6(w, "notice").text()).not.toContain("新预览已保留");
    } finally {
      w.unmount();
    }
  });
});

it("isolates batch confirmations between two actors opening the same experiment", async () => {
  const oldGet = get.getMockImplementation()!;
  const entry = { ...previewPayload("a".repeat(64)), id: "SAME-EXPERIMENT", request_id: "demo" };
  get.mockImplementation(async (url: string) => {
    if (url.endsWith("/experiments")) return { data: { experiments: [entry] } };
    if (url.endsWith("/batches")) return { data: { batches: [] } };
    return oldGet(url);
  });
  const open = async (actorId: string) => {
    const w = mount(ExperimentPreview, { props: {
      projectId: "P", branches, initialBranchId: "B1", workspaceId: "workspace-1", actorId,
    } });
    await flushPromises();
    await w.get("[data-testid='exp-tab-list']").trigger("click");
    await flushPromises();
    expect(w.find("[data-testid='exp-batch-panel']").exists()).toBe(true);
    expect(w.get(".exp-bar").text()).toContain("离线渲染 · 模拟账单");
    expect(w.text()).toContain("指标导入已开放");
    expect(w.get(".exp-bar").text()).not.toContain("不渲染");
    return w;
  };
  const q = {
    experiment_id: entry.id, quote_id: "e".repeat(64), input_hash: "a".repeat(64), total_limit_cny: 3.43,
    can_confirm: true, affordable: true, blockers: [], unknowns: [], control: {}, actions: [], variants: {},
    rule_version: "v1", rate_version: "v1", shared_savings_cny: 0, history_paid_cny: 0.27,
  };
  const a = await open("alice");
  try {
    post.mockResolvedValueOnce({ data: q });
    await a.get("[data-testid='batch-quote-btn']").trigger("click");
    await flushPromises();
    post.mockRejectedValueOnce(new Error("ack lost"));
    await a.get("[data-testid='batch-confirm-btn']").trigger("click");
    await flushPromises();
    expect(a.find("[data-testid='batch-unresolved']").exists()).toBe(true);
  } finally { a.unmount(); }
  const b = await open("bob");
  try {
    expect(b.find("[data-testid='batch-unresolved']").exists()).toBe(false);
  } finally { b.unmount(); }
});

it("localizes the sample fields, licenses and server labels without translating entered narration", async ({ onTestFinished }) => {
  onTestFinished(() => setupLocale("zh"));
  await setupLocale("ru");
  const w = mount(ExperimentPreview, { props: { projectId: "P", branches, initialBranchId: "B1" } });
  await flushPromises();
  const narration = w.get<HTMLTextAreaElement>("[data-testid='exp-a-narration']");
  expect(narration.element.value).toContain("Кофе");
  expect(w.text()).toContain("Синтезированная музыка");
  await narration.setValue("自家新鲜咖啡");
  const preview = previewPayload("a".repeat(64), "自家新鲜咖啡");
  preview.variants[0].pending_outputs[0].label = "镜 1 配音";
  post.mockResolvedValueOnce({ data: preview });
  await w.get("[data-testid='exp-preview-btn']").trigger("click");
  await flushPromises();
  expect(w.text()).toContain("Кадр 1 · озвучка");
  expect(w.text()).toContain("自家新鲜咖啡");
  expect(w.text()).not.toMatch(/开头画面|镜 1 配音|generated|fade/);
  w.unmount();
});
