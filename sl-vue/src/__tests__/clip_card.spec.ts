import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import ClipCard from "@/components/clip/ClipCard.vue";
import ReviewOpsPanel from "@/components/clip/ReviewOpsPanel.vue";
import { MOCK_STORYBOARD } from "@/fixtures/storyboard_mock";
import { setupLocale } from "@/i18n";

describe("ReviewOpsPanel", () => {
  afterEach(() => setupLocale("zh"));

  it("counts Russian edits and keeps the original hint identifiers", async () => {
    await setupLocale("ru");
    const wrapper = mount(ReviewOpsPanel, { props: { clip: MOCK_STORYBOARD.clip_nodes[0] } });
    const click = async (label: string) => {
      const button = wrapper.findAll("button").find((item) => item.text() === label);
      if (!button) throw new Error(`Missing button: ${label}`);
      await button.trigger("click");
    };

    await click("2. Создать заново");
    expect(wrapper.findAll("button").map((button) => button.text())).toContain("Создать заново");
    await click("Приблизить");
    expect(wrapper.text()).toContain("Создать заново (1 правка)");
    await click("Ярче");
    expect(wrapper.text()).toContain("Создать заново (2 правки)");
    const extraEdits = ["Заменить героя", "Без текста", "Больше движения"];
    for (const edit of extraEdits) await click(edit);
    expect(wrapper.text()).toContain("Создать заново (5 правок)");
    for (const edit of extraEdits) await click(edit);
    await wrapper.get("input").setValue("  Снять в офисе  ");
    await click("Создать заново (2 правки и пожелания)");
    expect(wrapper.emitted("regenerate")).toEqual([
      [{ hints: ["closer_shot", "brighter"], customNote: "Снять в офисе" }],
    ]);

    await click("2. Создать заново");
    await click("Отдалить");
    await click("Создать заново (1 правка)");
    expect(wrapper.emitted("regenerate")?.[1]).toEqual([
      { hints: ["wider_shot"], customNote: "" },
    ]);
  });
});

describe("ClipCard", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
  });

  it("renders status badge for pending clip", () => {
    const clip = MOCK_STORYBOARD.clip_nodes[0];
    const wrapper = mount(ClipCard, { props: { clip } });
    expect(wrapper.text()).toContain("待生成");
  });

  it("shows dirty reason banner when status=dirty", () => {
    const clip = MOCK_STORYBOARD.clip_nodes[2];
    const wrapper = mount(ClipCard, { props: { clip } });
    expect(wrapper.text()).toContain("人物近 + 不要文字");
  });

  it("emits select event when clickable and clicked", async () => {
    const clip = MOCK_STORYBOARD.clip_nodes[0];
    const wrapper = mount(ClipCard, { props: { clip, clickable: true } });
    await wrapper.trigger("click");
    expect(wrapper.emitted("select")).toBeTruthy();
    expect(wrapper.emitted("select")![0]).toEqual([clip.clip_id]);
  });

  it("renders cost with warn tone for high cost", () => {
    const clip = {
      ...MOCK_STORYBOARD.clip_nodes[0],
      cost: { ...MOCK_STORYBOARD.clip_nodes[0].cost, clip_cny: 2.5 },
    };
    const wrapper = mount(ClipCard, { props: { clip } });
    expect(wrapper.html()).toContain("text-amber-400");
  });
});
