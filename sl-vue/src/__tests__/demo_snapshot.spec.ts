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
