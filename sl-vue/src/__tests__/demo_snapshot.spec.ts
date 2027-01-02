import { existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";

const DATA = resolve(__dirname, "../../public/demo-data");
const text = readFileSync(resolve(DATA, "snapshot.json"), "utf-8");
const snapshot = JSON.parse(text) as Record<string, any>;

afterEach(() => vi.unstubAllEnvs());

describe("online demo data", () => {
  it("includes the photo story catalog for the Effects page", () => {
    const stories = snapshot["GET /api/v1/web/effects/stories"];
    expect(stories.jobs).toEqual([]);
    expect(stories.scenes.length).toBeGreaterThan(0);
    expect(stories.defaults.length).toBeGreaterThan(0);
    expect(stories.indices).toHaveLength(stories.defaults.length);
  });

  it("has every picture and video it points to, and nothing left on the API", () => {
    const files = [...new Set(text.match(/demo-assets\/[\w.]+/g) ?? [])];
    expect(files.length).toBeGreaterThan(20);
    expect(files.filter((f) => !existsSync(resolve(DATA, f)))).toEqual([]);
    expect(text).not.toMatch(/url": "\/api\//);
  });

  it("finds the lead, places and props whose addresses the canvas builds itself", async () => {
    vi.stubEnv("VITE_DEMO", "1");
    vi.resetModules();
    const { demoAssetUrl, setDemoMedia } = await import("@/demo/mode");
    setDemoMedia(snapshot.media);
    const { productImageUrl, projectCharacterUrl } = await import("@/api/webApi");
    const film = Object.values(snapshot).find((v) => v?.character && v.subjects?.length);
    expect(film.subjects.length).toBe(3);
    const urls = [projectCharacterUrl(film.id, "used", "v"), ...film.subjects.map((s: { id: string }) => productImageUrl(s.id, "v"))];
    for (const url of urls) expect(url).toContain("demo-data/demo-assets/");
    expect(demoAssetUrl("/api/v1/web/materials/unknown/images/0")).toBeNull();
  });
});

describe("featured demo films", () => {
  it.each(["zh", "en", "ru"] as const)("serves complete projects and published media in %s", async (lang) => {
    const { setupLocale } = await import("@/i18n");
    await setupLocale(lang);
    const { addFilms, filmBoard, films } = await import("@/demo/films");
    const data = JSON.parse(text);
    const key = "GET /api/v1/web/projects";
    const originals = data[key].items.slice();
    addFilms(data);
    expect(data[key].items.slice(2)).toEqual(originals);
    const media = (file: string) => expect(existsSync(resolve(__dirname, "../../../site", file)), file).toBe(true);
    for (const film of films()) {
      const p = data[key + "/" + film.id];
      expect(p.status).toBe("completed");
      expect(p.shots).toHaveLength(12);
      expect(p.shots.reduce((sum: number, s: { duration_sec: number }) => sum + s.duration_sec, 0)).toBeCloseTo(30);
      if (film.id === "cut") expect(p.final_video.url).toBe(`media/promo-${lang}.mp4`);
      if (film.id === "undo") {
        const name = lang === "zh" ? "undo" : `undo-${lang}`;
        expect(p.final_video.url).toBe(`media/films/${name}.mp4`);
        expect(p.final_video.download_url).toBe(p.final_video.url);
        expect(filmBoard(film.id, 1)).toBe(`media/films/${name}-board1.jpg`);
        for (const n of [1, 2, 7, 11, 12]) expect(p.shots[n - 1].preview_url).toBe(`media/films/${name}${n}.mp4`);
        for (const n of [2, 7, 12]) expect(p.shots[n - 1].first_frame_url).toBe(`media/films/${name}${n}.jpg`);
      }
      media(p.final_video.url);
      media(p.cover_url);
      for (let n = 1; n <= film.boards; n++) media(filmBoard(film.id, n));
      for (const shot of p.shots) {
        media(shot.first_frame_url);
        media(shot.preview_url);
      }
    }
  });
});
