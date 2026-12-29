import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { setupLocale } from "@/i18n";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import optionsFixture from "@/fixtures/web_options_fixture.json";
import NewProjectView from "@/views/NewProjectView.vue";
import type { WebOptionsResponse } from "@/types/web";

const mockPush = vi.fn();

vi.mock("vue-router", () => ({
  useRouter: () => ({ push: mockPush }),
  RouterLink: { props: ["to"], template: "<a :href=\"to\"><slot /></a>" },
}));

vi.mock("@/api/webApi", () => ({
  fetchWebOptions: vi.fn(),
  createProject: vi.fn(),
  extractApiError: vi.fn((err: unknown, fallback = "error") =>
    err instanceof Error ? err.message : fallback,
  ),
}));

import * as webApi from "@/api/webApi";

describe("NewProjectView /options contract", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.clearAllMocks();
    vi.mocked(webApi.fetchWebOptions).mockResolvedValue(optionsFixture as WebOptionsResponse);
  });

  afterEach(() => setupLocale("zh"));

  it("formats both fixed and ranged model durations in Russian", async () => {
    await setupLocale("ru");
    const w = mount(NewProjectView);
    await flushPromises();
    const caps = w.get('[data-testid="provider-caps"]');
    expect(caps.text()).toContain("5 с / 10 с");
    await w.get('[data-testid="provider-select"]').setValue("kling4_flash");
    expect(caps.text()).toContain("3–20 с");
  });

  it("keeps native scenes closed even with an available, priced single-shot model", async () => {
    const options = structuredClone(optionsFixture) as WebOptionsResponse;
    options.video_providers.push({
      ...options.video_providers[0], name: "kling3", available: true, price_verified: true,
      multi_shot: true,
      scene: {
        documented: true, adapter: "offline_only", price_verified: false,
        purchasable: false, reason: "原生整场未开放",
      },
    });
    vi.mocked(webApi.fetchWebOptions).mockResolvedValue(options);
    const wrapper = mount(NewProjectView);
    await flushPromises();
    const provider = wrapper.get('[data-testid="provider-select"]');
    await provider.setValue("kling3");
    expect(wrapper.get('[data-testid="scene-status"]').text()).toBe("原生整场未开放");
    expect(wrapper.text()).toContain("逐镜单价已按官方核实");
    await provider.setValue(options.video_providers[0].name);
    expect(wrapper.find('[data-testid="scene-status"]').exists()).toBe(false);
  });

  it("renders non-empty value & label for style/character/skill dropdowns from real /options JSON fixture and shows descriptions", async () => {
    const wrapper = mount(NewProjectView);
    await flushPromises();

    const styleSelect = wrapper.get('[data-testid="style-select"]');
    const charSelect = wrapper.get('[data-testid="character-select"]');
    const skillSelect = wrapper.get('[data-testid="skill-select"]');

    // Every option from fixture has non-empty value and label
    const styleOptions = styleSelect.findAll("option").slice(1);
    expect(styleOptions.length).toBe(optionsFixture.styles.length);
    for (const [idx, opt] of styleOptions.entries()) {
      expect(opt.attributes("value")).toBe(optionsFixture.styles[idx].value);
      expect(opt.text().trim()).toBe(optionsFixture.styles[idx].label);
      expect(opt.text().trim().length).toBeGreaterThan(0);
    }

    const charOptions = charSelect.findAll("option").slice(1);
    expect(charOptions.length).toBe(optionsFixture.characters.length);
    for (const [idx, opt] of charOptions.entries()) {
      expect(opt.attributes("value")).toBe(optionsFixture.characters[idx].value);
      expect(opt.text().trim()).toBe(optionsFixture.characters[idx].label);
    }

    const skillOptions = skillSelect.findAll("option").slice(1);
    expect(skillOptions.length).toBe(optionsFixture.skills.length);
    for (const [idx, opt] of skillOptions.entries()) {
      expect(opt.attributes("value")).toBe(optionsFixture.skills[idx].value);
      expect(opt.text().trim()).toBe(optionsFixture.skills[idx].label);
    }

    // Default style stays empty ("默认风格") so backend default applies unless user picks one
    expect((styleSelect.element as HTMLSelectElement).value).toBe("");

    // Select specific style, character, and skill -> descriptions appear and submit sends exact values
    await styleSelect.setValue("hot_news_commentary");
    await charSelect.setValue("su_wan");
    await skillSelect.setValue("douyin_viral");
    expect(wrapper.text()).toContain(optionsFixture.styles[1].description);
    expect(wrapper.text()).toContain(optionsFixture.characters[0].description);
    expect(wrapper.text()).toContain(optionsFixture.skills[1].description);

    vi.mocked(webApi.createProject).mockResolvedValue({
      id: "P_NEW_1",
      title: "test",
      theme: "契约测试选题",
      mode: "vertical",
      status: "scripting",
      conversation_id: "web:P_NEW_1",
      storyboard_id: null,
      last_video_id: null,
      cover_asset_id: "",
      cover_url: "",
      error: "",
      created_at: "",
      updated_at: "",
      preferences: { style_name: "hot_news_commentary", character_key: "su_wan", skill_id: "douyin_viral" },
      plans: [],
      selected_choice: null,
      shots: [],
      current_review_index: null,
      final_video: null,
      cost: { estimated_total_cny: 0, spent_cny: 0 },
      events: [],
    });

    await wrapper.get("textarea").setValue("契约测试选题");
    await wrapper.get("form").trigger("submit");
    await flushPromises();

    expect(webApi.createProject).toHaveBeenCalledWith({
      theme: "契约测试选题",
      mode: "vertical",
      style_name: "hot_news_commentary",
      character: "su_wan",
      skill: "douyin_viral",
      video_provider: null,
    });
  });

  it("lists video models from /options with capability chips and sends the chosen one", async () => {
    const wrapper = mount(NewProjectView);
    await flushPromises();
    const select = wrapper.find('[data-testid="provider-select"]');
    expect(select.exists()).toBe(true);
    const labels = select.findAll("option").map((o) => o.text());
    expect(labels.some((t) => t.includes("可灵 4.0 Flash"))).toBe(true);
    await select.setValue("kling4_flash");
    const caps = wrapper.find('[data-testid="provider-caps"]').text();
    expect(caps).toContain("3–20s");
    expect(caps).toContain("角色参考图 ≤ 9 张");
    expect(caps).toContain("未配置密钥");
    await wrapper.find("textarea").setValue("模型选择测试");
    await wrapper.find("form").trigger("submit.prevent");
    await flushPromises();
    expect(webApi.createProject).toHaveBeenCalledWith(
      expect.objectContaining({ theme: "模型选择测试", video_provider: "kling4_flash" }),
    );
  });
});
