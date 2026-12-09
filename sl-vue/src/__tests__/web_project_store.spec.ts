import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ReviewOpsPanel from "@/components/clip/ReviewOpsPanel.vue";
import StoryboardEditor from "@/components/workbench/StoryboardEditor.vue";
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
  startProjectGeneration: vi.fn(),
  reviewProjectClip: vi.fn(),
  resumeProject: vi.fn(),
  scoreProject: vi.fn(),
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

describe("StoryboardEditor", () => {
  it("enforces P2 narration char limit (40 for 5s, 82 for 10s) and emits valid edits", async () => {
    const wrapper = mount(StoryboardEditor, {
      props: {
        shots: [makeShot()],
        submitting: false,
        canStartGeneration: true,
      },
    });

    const textareas = wrapper.findAll("textarea");
    expect(textareas).toHaveLength(2);

    // Type > 40 Chinese chars into 5s shot
    await textareas[0].setValue("这是一段故意超过四十个字长度上限的口播文案用来验证前端实时字数提示和保存拦截是否生效哈哈");
    expect(wrapper.text()).toContain("超出 5 秒镜头口播字数上限");

    // Start generation button should be disabled when over limit
    const startBtn = wrapper.findAll("button").find((b) => b.text().includes("开始逐段生成"));
    expect(startBtn?.attributes("disabled")).toBeDefined();

    // Switch shot to 10s -> limit becomes 82 -> valid!
    const btn10s = wrapper.findAll("button").find((b) => b.text().trim() === "10秒");
    await btn10s?.trigger("click");
    expect(wrapper.text()).not.toContain("超出");

    // Save button now enabled and emits save-shot
    const saveBtn = wrapper.findAll("button").find((b) => b.text().includes("保存本段修改"));
    expect(saveBtn?.attributes("disabled")).toBeUndefined();
    await saveBtn?.trigger("click");

    const emitted = wrapper.emitted("save-shot");
    expect(emitted).toBeTruthy();
    expect(emitted?.[0]?.[0]).toBe(0);
    expect(emitted?.[0]?.[1]).toMatchObject({ duration_sec: 10 });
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
