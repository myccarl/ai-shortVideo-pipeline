import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ReviewOpsPanel from "@/components/clip/ReviewOpsPanel.vue";
import StudioCenter from "@/components/studio/StudioCenter.vue";
import StudioSidePanel from "@/components/studio/StudioSidePanel.vue";
import { toStudioShots } from "@/components/studio/studioTypes";
import { MOCK_STORYBOARD } from "@/fixtures/storyboard_mock";
import { useWebProjectStore } from "@/stores/webProjectStore";
import { CLIP_STATUS_LABELS, formatClipStatus, type WebProjectDetail, type WebShot } from "@/types/web";

vi.mock("@/api/webApi", () => ({
  fetchWebOptions: vi.fn(),
  listProjects: vi.fn(),
  createProject: vi.fn(),
  fetchProject: vi.fn(),
  selectProjectPlan: vi.fn(),
  updateProjectShot: vi.fn(),
  editShotScript: vi.fn(),
  startProjectGeneration: vi.fn(),
  reviewProjectClip: vi.fn(),
  resumeProject: vi.fn(),
  scoreProject: vi.fn(),
  selectClipVersion: vi.fn(),
  pickFrameOption: vi.fn(),
  presentCandidates: vi.fn(),
  buildAuthorizedAssetUrl: vi.fn((url: string) => url),
  extractApiError: vi.fn((err: unknown, fallback = "error") =>
    err instanceof Error ? err.message : fallback,
  ),
}));

import * as webApi from "@/api/webApi";

function makeShot(overrides: Partial<WebShot> = {}): WebShot {
  return {
    index: 0,
    clip_no: 1,
    clip_id: "C1",
    narration_segment: "三秒看懂核心变化。",
    narration_limit: 40,
    scene_summary: "开场画面",
    image_prompt: "city neon night",
    kling_prompt: "slow push in city neon",
    duration_sec: 5,
    status: "pending",
    regen_count: 0,
    dirty_reason: "",
    editable: true,
    preview_asset_id: "",
    preview_url: "",
    estimated_cost_cny: 0.61,
    ...overrides,
  };
}

function makeProject(overrides: Partial<WebProjectDetail> = {}): WebProjectDetail {
  return {
    id: "PROJ01",
    title: "测试视频项目",
    theme: "测试选题",
    mode: "vertical",
    status: "storyboard_ready",
    conversation_id: "web:PROJ01",
    storyboard_id: "SB01",
    last_video_id: null,
    cover_asset_id: "",
    cover_url: "",
    error: "",
    created_at: "2026-12-08T12:00:00",
    updated_at: "2026-12-08T12:00:00",
    preferences: { style_name: "hot_news_commentary", character_key: "", skill_id: "" },
    plans: [],
    selected_choice: 1,
    shots: [makeShot()],
    current_review_index: null,
    final_video: null,
    cost: { estimated_total_cny: 1.22, spent_cny: 0 },
    events: [
      {
        id: 10,
        project_id: "PROJ01",
        type: "message",
        payload: { text: "初始消息" },
        created_at: "",
      },
    ],
    ...overrides,
  };
}

describe("useWebProjectStore", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.clearAllMocks();
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("ignores a late budget confirmation after changing projects", async () => {
    const store = useWebProjectStore();
    store.currentProject = makeProject({ status: "reviewing" });
    vi.mocked(webApi.reviewProjectClip).mockResolvedValueOnce({
      project_id: "PROJ01", index: 0, status: "generating", action: "regenerate",
    });
    const pending = store.reviewClip(0, { action: "regenerate", note: "暖色调", candidates: 2,
      quote_id: "quote", max_cost_cny: 6.50, request_id: "request" });
    store.currentProject = makeProject({ id: "PROJ02", status: "completed" });
    expect(await pending).toBe(false);
    expect(store.currentProject.status).toBe("completed");
  });

  it("confirms the amount that Continue adds to the reservation", async () => {
    const store = useWebProjectStore();
    store.currentProject = makeProject({
      status: "reviewing", cost: { estimated_total_cny: 5.82, spent_cny: 5.61, continue_extra_cny: 2.4 },
    });
    vi.mocked(webApi.reviewProjectClip).mockResolvedValueOnce({
      project_id: "PROJ01", index: 0, status: "generating", action: "continue",
    });
    await store.reviewClip(0, { action: "continue" });
    expect(webApi.reviewProjectClip).toHaveBeenCalledWith("PROJ01", 0, { action: "continue", max_cost_cny: 2.4 });
  });

  it("reports saved edits independently from the current cut's stale flag", async () => {
    const store = useWebProjectStore();
    const shot = makeShot({ script_stale: true });
    const project = makeProject({ status: "completed", final_stale: false, shots: [shot] });
    store.currentProject = project;
    vi.mocked(webApi.editShotScript).mockResolvedValueOnce({ changed: true, shot, project });
    await store.editScript(0, { visual_prompt: "新场景" });
    expect(store.notice).toContain("已保存");
    vi.mocked(webApi.editShotScript).mockResolvedValueOnce({ changed: false, shot, project: { ...project, final_stale: true } });
    await store.editScript(0, { visual_prompt: "新场景" });
    expect(store.notice).toContain("没有改动");
  });

  it("ignores stale detail and SSE updates after picking a frame", async () => {
    const store = useWebProjectStore();
    let finish!: (value: WebProjectDetail) => void;
    vi.mocked(webApi.fetchProject)
      .mockReturnValueOnce(new Promise(resolve => { finish = resolve; }))
      .mockResolvedValueOnce(makeProject({ shots: [makeShot({ frame_pick: 1 })] }));
    const old = store.loadProject("PROJ01", true);
    await store.loadProject("PROJ01", true);
    finish(makeProject({ status: "generating" }));
    await old;
    store.applyEvent({ id: 8, type: "status", payload: { status: "generating" }, project_id: "PROJ01", created_at: "" });
    expect(store.currentProject?.status).toBe("storyboard_ready");
    expect(store.currentProject?.shots[0].frame_pick).toBe(1);
  });

  it("attaches the correct presentation when writes finish out of order", async () => {
    const store = useWebProjectStore();
    const project = makeProject({ shots: [makeShot({ selection_tracking: true })] });
    store.currentProject = project;
    let first!: (value: string) => void;
    vi.mocked(webApi.presentCandidates).mockReturnValueOnce(new Promise(resolve => { first = resolve; }))
      .mockResolvedValueOnce("sorted");
    vi.mocked(webApi.fetchProject).mockResolvedValueOnce(project);
    store.present(0, "frame", [1,2]);
    store.present(0, "frame", [2,1]);
    first("original");
    await store.pickFrame(0, 2);
    expect(webApi.pickFrameOption).toHaveBeenCalledWith("PROJ01", 0, 2, undefined, "sorted");
  });

  it("loads project, tracks lastEventId, deduplicates SSE events, and refreshes on status transition", async () => {
    const initial = makeProject({ status: "generating" });
    const refreshed = makeProject({ status: "reviewing", current_review_index: 0 });
    vi.mocked(webApi.fetchProject)
      .mockResolvedValueOnce(initial)
      .mockResolvedValueOnce(refreshed);

    const store = useWebProjectStore();
    await store.loadProject("PROJ01");

    expect(store.currentProject?.id).toBe("PROJ01");
    expect(store.lastEventId).toBe(10);

    // Duplicate event id=10 is ignored
    store.applyEvent({
      id: 10,
      project_id: "PROJ01",
      type: "message",
      payload: { text: "dup" },
      created_at: "",
    });
    expect(store.currentProject?.events).toHaveLength(1);

    // Progress event updates progress bar and status
    store.applyEvent({
      id: 11,
      project_id: "PROJ01",
      type: "progress",
      payload: { progress: 65, message: "第 1 段已生成", status: "reviewing" },
      created_at: "",
    });

    expect(store.lastEventId).toBe(11);
    expect(store.progressPercent).toBe(65);
    expect(store.progressMessage).toBe("第 1 段已生成");
    expect(store.currentProject?.status).toBe("reviewing");

    // Debounced silent refresh fires
    await vi.advanceTimersByTimeAsync(200);
    expect(webApi.fetchProject).toHaveBeenCalledTimes(2);
    expect(store.currentProject?.current_review_index).toBe(0);
  });

  it("续跑时镜头已经拍好：回到审核，不显示正在续跑", async () => {
    vi.mocked(webApi.fetchProject)
      .mockResolvedValueOnce(makeProject({ status: "interrupted" }))
      .mockResolvedValue(makeProject({ status: "reviewing", current_review_index: 1 }));
    vi.mocked(webApi.resumeProject).mockResolvedValue({ project_id: "PROJ01", status: "reviewing", resume_index: 1 });
    const store = useWebProjectStore();
    await store.loadProject("PROJ01");

    expect(await store.resume()).toBe(true);
    expect(store.currentProject).toMatchObject({ status: "reviewing", current_review_index: 1 });
    expect(store.notice).toBe("第 2 段已经拍好，请确认后继续");
  });

  it("handles resume and score actions", async () => {
    vi.mocked(webApi.fetchProject).mockResolvedValue(makeProject({ status: "interrupted" }));
    vi.mocked(webApi.resumeProject).mockResolvedValue({
      project_id: "PROJ01",
      status: "generating",
      resume_index: 1,
    });
    vi.mocked(webApi.scoreProject).mockResolvedValue({
      project_id: "PROJ01",
      score: 9,
      memory_written: true,
      memory_id: "M1",
      message: "已记录 9 分并沉淀偏好",
    });

    const store = useWebProjectStore();
    await store.loadProject("PROJ01");

    const okResume = await store.resume();
    expect(okResume).toBe(true);
    expect(store.currentProject?.status).toBe("generating");

    const scoreRes = await store.submitScore(9);
    expect(scoreRes?.score).toBe(9);
    expect(store.notice).toContain("9 分");
  });
});

describe("StudioCenter 分镜编辑（W2）", () => {
  function mountCenter(project: WebProjectDetail) {
    return mount(StudioCenter, {
      props: {
        project,
        shots: toStudioShots(project),
        selected: 0,
        previewVersion: {},
        finalUrl: "",
        submitting: false,
        progressPercent: 0,
        progressMessage: "",
        connectionState: "open",
        charsPerSec: 8.2,
      },
    });
  }

  it("enforces narration char limit (40 for 5s, 82 for 10s) and saves the shot", async () => {
    const wrapper = mountCenter(makeProject());
    const textareas = wrapper.findAll("textarea");
    expect(textareas).toHaveLength(2);

    await textareas[0].setValue("这是一段故意超过四十个字长度上限的口播文案用来验证前端实时字数提示和保存拦截是否生效哈哈");
    expect(wrapper.text()).toMatch(/\d+ \/ 40 字/);
    const saveBtn = () => wrapper.findAll("button").find((b) => b.text().includes("保存这个镜头"));
    expect(saveBtn()?.attributes("disabled")).toBeDefined();

    await wrapper.get('[data-testid="duration-select"]').setValue("10");
    expect(wrapper.text()).toMatch(/\d+ \/ 82 字/);
    expect(saveBtn()?.attributes("disabled")).toBeUndefined();
    await saveBtn()?.trigger("click");

    const emitted = wrapper.emitted("save-shot");
    expect(emitted?.[0]?.[0]).toBe(0);
    expect(emitted?.[0]?.[1]).toMatchObject({ duration_sec: 10 });
  });

  it("asks for confirmation with the estimate before starting generation", async () => {
    const wrapper = mountCenter(makeProject());
    const start = wrapper.findAll("button").find((b) => b.text() === "开始生成");
    await start?.trigger("click");
    expect(wrapper.emitted("start-generation")).toBeFalsy();
    const confirm = wrapper.findAll("button").find((b) => b.text().includes("确认生成"));
    expect(confirm?.text()).toContain("¥1.22");
    await confirm?.trigger("click");
    expect(wrapper.emitted("start-generation")).toHaveLength(1);
  });

  it("shows versions and the use-this-version button for the clip under review", async () => {
    const project = makeProject({
      status: "reviewing",
      current_review_index: 0,
      shots: [
        makeShot({
          status: "waiting_review",
          current_version: 2,
          versions: [
            { n: 1, note: "初版", hints: [], cost_cny: 0.6, created_at: "", url: "/v1.mp4" },
            { n: 2, note: "暗一点", hints: [], cost_cny: 0.6, created_at: "", url: "/v2.mp4" },
          ],
        }),
      ],
    });
    const wrapper = mountCenter(project);
    const strip = wrapper.get('[data-testid="version-strip"]');
    expect(strip.text()).toContain("v1 · 初版");
    expect(strip.text()).toContain("v2 · 暗一点");
    await strip.findAll("button")[0].trigger("click");
    expect(wrapper.emitted("pick-version")?.[0]).toEqual([0, 1]);
    const next = wrapper.get('[data-testid="use-this-version"]');
    expect(next.text()).not.toContain("¥");
    await next.trigger("click");
    expect(wrapper.emitted("continue")?.[0]).toEqual([0]);
    await wrapper.setProps({ project: { ...project, cost: { ...project.cost, continue_extra_cny: 2.4 } } });
    expect(next.text()).toContain("追加 ¥2.40 继续");
  });
});

describe("StudioSidePanel 对话改片（W2）", () => {
  it("quotes the cost before regenerating, and only for the clip under review", async () => {
    const project = makeProject({
      status: "reviewing",
      current_review_index: 1,
      shots: [makeShot({ status: "locked" }), makeShot({ index: 1, clip_no: 2, status: "waiting_review", estimated_cost_cny: 2.5 })],
    });
    const shots = toStudioShots(project);
    const wrapper = mount(StudioSidePanel, { props: { project, shots, selected: 1, previewVersion: {}, submitting: false } });

    await wrapper.get("textarea").setValue("光线暗一点");
    await wrapper.get('[data-testid="studio-composer"]').trigger("submit");
    const card = wrapper.get('[data-testid="confirm-card"]');
    expect(card.text()).toContain("¥2.50");
    expect(wrapper.emitted("regenerate")).toBeFalsy();
    await card.findAll("button").find((b) => b.text() === "生成")?.trigger("click");
    expect(wrapper.emitted("regenerate")?.[0]).toEqual([1, "光线暗一点"]);

    // locked clip: explains instead of spending
    await wrapper.setProps({ selected: 0 });
    await wrapper.get("textarea").setValue("换个场景");
    await wrapper.get('[data-testid="studio-composer"]').trigger("submit");
    expect(wrapper.emitted("regenerate")).toHaveLength(1);
    expect(wrapper.text()).toContain("已经锁定");
  });
});

describe("CLIP_STATUS_LABELS", () => {
  it("maps every ClipStatus value to a Chinese label without English leaks", () => {
    expect(formatClipStatus("pending")).toBe("待生成");
    expect(formatClipStatus("in_progress")).toBe("生成中");
    expect(formatClipStatus("waiting_review")).toBe("待审核");
    expect(formatClipStatus("dirty")).toBe("需重审");
    expect(formatClipStatus("locked")).toBe("已通过");
    expect(formatClipStatus("cancelled")).toBe("已取消");
    expect(formatClipStatus("failed")).toBe("失败");
    for (const label of Object.values(CLIP_STATUS_LABELS)) {
      expect(/[\u4e00-\u9fa5]/.test(label)).toBe(true);
    }
  });
});

describe("ReviewOpsPanel theme variant", () => {
  it("supports dark variant for workbench while preserving light default", () => {
    const clip = MOCK_STORYBOARD.clip_nodes[1];
    const dark = mount(ReviewOpsPanel, { props: { clip, theme: "dark" } });
    expect(dark.html()).toContain("bg-slate-900");
    expect(dark.html()).not.toContain("bg-white");

    const light = mount(ReviewOpsPanel, { props: { clip } });
    expect(light.html()).toContain("bg-white");
  });
});
