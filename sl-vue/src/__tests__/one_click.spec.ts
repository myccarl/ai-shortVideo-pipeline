import { describe, expect, it } from "vitest";
import { stories } from "@/components/oneclick/stories";
import { duration, footage, makeDraft, mediaKeys, type Brief } from "@/components/oneclick/story";

describe("一键成片", () => {
  it.each(["zh", "en", "ru"] as const)("opens independent story variants in %s", locale => {
    const i = { zh: 0, en: 1, ru: 2 }[locale];
    for (const story of stories) {
      const topic = story.topic[i];
      const brief: Brief = { locale, topic, mode: "idea", reference: "" };
      const first = makeDraft(brief, "9:16", false);
      const next = makeDraft(brief, "16:9", false, 45, 1);
      expect(first.title).toBe(story.variants[0].title[i]);
      expect(next.title).toBe(story.variants[1].title[i]);
      expect(next.title).not.toBe(first.title);
      expect(duration(next.shots)).toBeCloseTo(45);
      for (const shot of [...first.shots, ...next.shots]) {
        expect(mediaKeys).toContain(shot.media);
        expect(footage(shot.media).clip).toBeTruthy();
        expect(footage(shot.media).image).toBeTruthy();
      }
      first.shots[0].text = "Edited";
      expect(makeDraft(brief, "9:16", false).shots[0].text).not.toBe("Edited");
    }
  });

  it("keeps punctuation, whitespace and the original even if the script matches an example", () => {
    for (const topic of ["  🌧 下雨了。\n Кофе?  Here!  ", stories[0].topic[0], "测试。".repeat(110)]) {
      const draft = makeDraft({ topic, mode: "copy", reference: "", locale: "en" }, "1:1", true, 30);
      expect(draft.locked).toBe(true);
      expect(draft.shots.map(s => s.text).join("")).toBe(topic);
      expect(duration(draft.shots)).toBeCloseTo(30);
      expect(draft.shots.every(s => s.seconds > 0)).toBe(true);
      expect(draft.shots.length).toBeLessThanOrEqual(100);
    }
  });

  it("borrows only the line lengths of the reference and preserves the user's text", () => {
    const topic = "🌧123456789";
    const draft = makeDraft({ mode: "reference", locale: "ru", topic, reference: "abc\nabcdefg" }, "9:16", true);
    expect(draft.shots.map(s => s.text)).toEqual(["🌧12", "3456789"]);
    expect(draft.locked).toBe(false);
  });

  it("does not attach the café story to an unrelated idea", () => {
    const topic = "The day the sun went out.";
    const draft = makeDraft({ mode: "idea", locale: "en", topic, reference: "" }, "16:9", false);
    expect(draft.title).toEqual(topic);
    expect(draft.shots.map(s => s.text).join("")).toEqual(topic);
  });
});
