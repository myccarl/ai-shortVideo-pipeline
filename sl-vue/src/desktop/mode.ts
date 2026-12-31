import client from "@/api/client";

/** Desktop app (VITE_DESKTOP=1, see desktop/): only the product video pages, for one person on their own computer. */
export const DESKTOP_MODE = import.meta.env.VITE_DESKTOP === "1";

export type KeyName = "deepseek" | "glm" | "kling" | "voice";
export interface DesktopSettings {
  keys: Record<KeyName, boolean>;
  data_dir: string;
  fake_mode: boolean;
}

const D = "/api/v1/desktop";

export async function fetchDesktopSettings(): Promise<DesktopSettings> {
  return (await client.get(`${D}/settings`)).data;
}

export async function saveDesktopKeys(keys: Partial<Record<KeyName, string>>): Promise<DesktopSettings["keys"]> {
  return (await client.put(`${D}/keys`, { keys })).data.keys;
}

/** Whether a video can be made: every service has a key, or nothing real is called. */
export function isReady(s: DesktopSettings): boolean {
  return s.fake_mode || Object.values(s.keys).every(Boolean);
}
