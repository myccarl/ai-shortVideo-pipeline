import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";

const settings = { keys: { deepseek: false, glm: false, kling: false, voice: false }, data_dir: "C:/films", fake_mode: false };
const client = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn(), post: vi.fn() }));
vi.mock("@/api/client", () => ({ default: client }));

async function app(path: string) {
  vi.resetModules();
  vi.stubEnv("VITE_DESKTOP", "1");
  window.history.replaceState(null, "", path);
  setActivePinia(createPinia());
  const router = (await import("@/router")).default;
  await router.push(path);
  return router;
}

describe("desktop app", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    settings.keys = { deepseek: false, glm: false, kling: false, voice: false };
    client.get.mockImplementation(async (url: string) => ({
      data: url.endsWith("/settings") ? settings : { me: { workspace: {} }, usage: null },
    }));
    client.put.mockImplementation(async (_url: string, body: { keys: Record<string, string> }) => ({
      data: { wrong: Object.keys(body.keys).filter((k) => body.keys[k] === "bad"), unchecked: [], keys: { ...settings.keys, ...Object.fromEntries(Object.entries(body.keys).map(([k, v]) => [k, !!v])) } },
    }));
  });

  it("asks for the keys first, then opens the videos", async () => {
    let router = await app("/");
    expect(router.currentRoute.value.name).toBe("desktop-settings");
    await router.push("/ecom");  // looking around needs no keys
    expect(router.currentRoute.value.name).toBe("ecom");
    await router.push("/ecom/new");
    expect(router.currentRoute.value.name).toBe("desktop-settings");
    settings.keys = { deepseek: true, glm: true, kling: true, voice: true };
    router = await app("/");
    expect(router.currentRoute.value.name).toBe("ecom");
    await router.push("/characters");  // not part of the desktop app
    expect(router.currentRoute.value.name).toBe("ecom");
  });

  it("allows browsing when locked and restores editing after an explicit retry", async () => {
    client.get.mockImplementation(async (url: string) => ({
      data: url.endsWith("/settings") ? { ...settings, keychain_unavailable: true } : { me: { workspace: {} } },
    }));
    const router = await app("/");
    expect(router.currentRoute.value.name).toBe("ecom");
    await router.push("/ecom/new");
    expect(router.currentRoute.value.name).toBe("desktop-settings");
    const View = (await import("@/views/DesktopSettingsView.vue")).default;
    const w = mount(View, { global: { plugins: [router] } });
    await flushPromises();
    expect(w.find("form").exists()).toBe(false);
    expect(w.text()).toContain("查看已有作品");
    client.post.mockResolvedValueOnce({ data: settings });
    await w.get("[data-testid=retry-keys]").trigger("click");
    await flushPromises();
    expect(client.post).toHaveBeenCalledWith("/api/v1/desktop/keys/retry");
    expect(w.find("form").exists()).toBe(true);
    expect(client.put).not.toHaveBeenCalled();
    w.unmount();
  });

  it("sends only the keys typed and clears them from the page", async () => {
    const router = await app("/settings");
    const View = (await import("@/views/DesktopSettingsView.vue")).default;
    const w = mount(View, { global: { plugins: [router] } });
    await flushPromises();
    await w.get("#key-kling").setValue(" test-kling ");
    await w.get("form").trigger("submit");
    await flushPromises();
    expect(client.put).toHaveBeenCalledWith("/api/v1/desktop/keys", { keys: { kling: "test-kling" } });
    expect((w.get("#key-kling").element as HTMLInputElement).value).toBe("");
    expect(w.get("[data-testid=key-kling]").text()).toContain("已填好");
    expect(w.get("[data-testid=key-glm]").text()).toContain("还没填");
    await w.get("#key-voice").setValue("bad");
    await w.get("form").trigger("submit");
    await flushPromises();
    expect(w.get("[data-testid=key-voice] [role=alert]").text()).toContain("没有保存");
    expect((w.get("#key-voice").element as HTMLInputElement).value).toBe("bad");
    w.unmount();
  });
});
