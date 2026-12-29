/** 每个模板的动态预览：assets/effects/<模板 id>.mp4 和同名剧照，由 scripts/effects 在本机画出来。 */
const clips = import.meta.glob<string>("@/assets/effects/*.mp4", { eager: true, query: "?url", import: "default" });
const stills = import.meta.glob<string>("@/assets/effects/*.webp", { eager: true, query: "?url", import: "default" });
const byId = (files: Record<string, string>) => Object.fromEntries(Object.entries(files).map(([path, url]) => [path.replace(/^.*\/|\.\w+$/g, ""), url]));
const clip = byId(clips);
const still = byId(stills);

export const effectMedia = (id: string) => ({ src: clip[id] ?? "", poster: still[id] ?? "" });
