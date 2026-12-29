import { setupLocale } from "@/i18n";
import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import SessionTimeline from "@/components/canvas/SessionTimeline.vue";
import CostSummaryBar from "@/components/canvas/CostSummaryBar.vue";
import { MOCK_EVENTS } from "@/fixtures/events_mock";
import { MOCK_STORYBOARD } from "@/fixtures/storyboard_mock";

describe("SessionTimeline", () => {
  it("renders all events with stage icons and Chinese labels", () => {
    const wrapper = mount(SessionTimeline, { props: { events: MOCK_EVENTS } });
    const html = wrapper.html();
    expect(html).toContain("📦");
    expect(html).toContain("🎬");
    expect(html).toContain("🎞️");
    const text = wrapper.text();
    expect(text).toContain("会话");
    expect(text).toContain("创建");
    expect(text).toContain("分镜");
    expect(text).toContain("已锁定");
    expect(text).toContain("片段");
    expect(text).toContain("通过");
    expect(text).toContain("重生成");
    expect(text).toContain("失败");
  });

  it("shows hints chips for regen events", () => {
    const wrapper = mount(SessionTimeline, { props: { events: MOCK_EVENTS } });
    expect(wrapper.text()).toContain("人物近");
    expect(wrapper.text()).toContain("不要文字");
  });

  it("highlights matching clip when prop set", () => {
    const wrapper = mount(SessionTimeline, {
      props: { events: MOCK_EVENTS, highlightedClipIndex: 3 },
    });
    expect(wrapper.html()).toContain("bg-brand-50");
  });

  it("emits select-clip on clip event click", async () => {
    const wrapper = mount(SessionTimeline, { props: { events: MOCK_EVENTS } });
    await wrapper.get("[data-testid='timeline-clip-1']").trigger("click");
    expect(wrapper.emitted("select-clip")).toBeTruthy();
    expect(wrapper.emitted("select-clip")![0]).toEqual([1]);
  });
});

describe("CostSummaryBar", () => {
  it("renders zero state when summary is null", () => {
    const wrapper = mount(CostSummaryBar, { props: { summary: null } });
    expect(wrapper.text()).toContain("无成本数据");
  });

  it("formats currency to 2 decimals", () => {
    const wrapper = mount(CostSummaryBar, {
      props: { summary: MOCK_STORYBOARD.cost_summary!, storyboardTitle: "测试" },
    });
    expect(wrapper.text()).toContain("¥3.55");
    expect(wrapper.text()).toContain("¥1.22");
    expect(wrapper.text()).toContain("¥0.60");
  });

  it("shows storyboard title", () => {
    const wrapper = mount(CostSummaryBar, {
      props: { summary: MOCK_STORYBOARD.cost_summary!, storyboardTitle: "AI 短视频" },
    });
    expect(wrapper.text()).toContain("AI 短视频");
  });
});

it("localizes clip hint identifiers without translating customer comments", async ({ onTestFinished }) => {
  onTestFinished(() => setupLocale("zh"));
  await setupLocale("ru");
  const event = { ...MOCK_EVENTS[5], comment: "把镜头再拉近一些" };
  const w = mount(SessionTimeline, { props: { events: [event] } });
  expect(w.text()).toContain("Приблизить");
  expect(w.text()).toContain("Без текста");
  expect(w.text()).toContain(event.comment);
  expect(w.text()).not.toMatch(/closer_shot|no_text/);
});
