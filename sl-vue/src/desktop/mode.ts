import client from "@/api/client";

/** Desktop app (VITE_DESKTOP=1, see desktop/): only the product video pages, for one person on their own computer. */
export const DESKTOP_MODE = import.meta.env.VITE_DESKTOP === "1";

export type KeyName = "deepseek" | "glm" | "kling" | "voice";
export interface DesktopSettings {
  keys: Record<KeyName, boolean>;
  data_dir: string;
  fake_mode: boolean;
  keychain_unavailable?: boolean;
}

const D = "/api/v1/desktop";

export async function fetchDesktopSettings(): Promise<DesktopSettings> {
  return (await client.get(`${D}/settings`)).data;
}

export async function retryDesktopKeys(): Promise<DesktopSettings> {
  return (await client.post(D + "/keys/retry")).data;
}

export interface SavedKeys {
  keys: DesktopSettings["keys"];
  /** refused by their service, so not saved */
  wrong: KeyName[];
  /** saved, but the service could not be reached */
  unchecked: KeyName[];
}

/** New keys are tried against their own service first (free). */
export async function saveDesktopKeys(keys: Partial<Record<KeyName, string>>): Promise<SavedKeys> {
  return (await client.put(`${D}/keys`, { keys })).data;
}

/** Whether a video can be made: every service has a key, or nothing real is called. */
export function isReady(s: DesktopSettings): boolean {
  return !s.keychain_unavailable && (s.fake_mode || Object.values(s.keys).every(Boolean));
}
