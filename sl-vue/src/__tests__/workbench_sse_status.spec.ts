import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import WorkbenchView from "@/views/WorkbenchView.vue";
import type { WebProjectDetail } from "@/types/web";

const mockPush = vi.fn();
vi.mock("vue-router", () => ({
  useRouter: () => ({ push: mockPush }),
}));

vi.mock("@/api/webApi", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/webApi")>();
  return {
    ...actual,
    fetchProject: vi.fn(),
    fetchWebOptions: vi.fn().mockResolvedValue(null),
  };
});

import * as webApi from "@/api/webApi";

class MockEventSource {
  static instances: MockEventSource[] = [];
  url: string;
  onopen: ((ev: Event) => unknown) | null = null;
  onmessage: ((ev: MessageEvent) => unknown) | null = null;
  onerror: ((ev: Event) => unknown) | null = null;
  closed = false;

  constructor(url: string) {
    this.url = url;
    MockEventSource.instances.push(this);
  }

  addEventListener(): void {}
  close(): void {
    this.closed = true;
  }
  triggerOpen(): void {
    this.onopen?.(new Event("open"));
  }
  triggerError(): void {
    this.onerror?.(new Event("error"));
  }
}

describe("WorkbenchView SSE connection indicator", () => {
  const originalEventSource = globalThis.EventSource;

  beforeEach(() => {
    setActivePinia(createPinia());
    vi.clearAllMocks();
    MockEventSource.instances = [];
    vi.stubGlobal("EventSource", MockEventSource);
  });

  afterEach(() => {
    vi.stubGlobal("EventSource", originalEventSource);
  });

  it("updates connection indicator reactively to 已连接 when EventSource opens", async () => {
    const project: WebProjectDetail = {
      id: "P_SSE_1",
      title: "SSE 连接状态测试",
      theme: "测试选题",
      mode: "vertical",
      status: "scripting",
      conversation_id: "web:P_SSE_1",
      storyboard_id: null,
      last_video_id: null,
      cover_asset_id: "",
      cover_url: "",
      error: "",
      created_at: "2026-12-09T02:28:59+00:00",
      updated_at: "2026-12-09T02:28:59+00:00",
      preferences: { style_name: "hot_news_commentary", character_key: "", skill_id: "" },
      plans: [],
      selected_choice: null,
      shots: [],
      current_review_index: null,
      final_video: null,
      cost: { estimated_total_cny: 0, spent_cny: 0 },
      events: [],
    };
    vi.mocked(webApi.fetchProject).mockResolvedValue(project);

    const wrapper = mount(WorkbenchView, { props: { id: "P_SSE_1" } });
    await flushPromises();

    expect(MockEventSource.instances).toHaveLength(1);
    expect(wrapper.text()).toContain("连接中");

    MockEventSource.instances[0].triggerOpen();
    await flushPromises();
    expect(wrapper.text()).toContain("已连接");

    MockEventSource.instances[0].triggerError();
    await flushPromises();
    expect(wrapper.text()).toContain("重连补发中");

    wrapper.unmount();
    expect(MockEventSource.instances[0].closed).toBe(true);
  });
});
