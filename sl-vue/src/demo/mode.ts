/**
 * Demo mode (VITE_DEMO=1): the workbench runs without a backend, read-only, on a snapshot of
 * real API responses recorded by scripts/demo/record_snapshot.py (public/demo-data/).
 * Used for the online demo on GitHub Pages; nothing is generated and nothing costs money.
 */
export const DEMO_MODE = import.meta.env.VITE_DEMO === "1";

export const DEMO_READ_ONLY_MESSAGE = "这是在线演示，只能浏览。部署自己的实例后即可真正生成视频。";

/** Media in the snapshot are stored as "demo-assets/<file>", served next to the app. */
export function demoAssetUrl(url: string): string | null {
  if (!DEMO_MODE) return null;
  const path = url.split("?")[0];
  const at = path.indexOf("demo-assets/");
  if (at < 0) return null;
  return `${import.meta.env.BASE_URL}demo-data/${path.slice(at)}`;
}
