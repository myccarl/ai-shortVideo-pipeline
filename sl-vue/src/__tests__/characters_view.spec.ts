import { flushPromises, mount } from "@vue/test-utils";
import { setupLocale } from "@/i18n";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/api/webApi", () => ({
  fetchCharacterLibrary: vi.fn(),
  createCharacter: vi.fn(),
  updateCharacter: vi.fn(),
  copyCharacter: vi.fn(),
  deleteCharacter: vi.fn(),
  uploadCharacterConsent: vi.fn(),
  uploadCharacterAsset: vi.fn(),
  patchCharacterAsset: vi.fn(),
  requestTurnaround: vi.fn(),
  adoptTurnaroundCandidate: vi.fn(),
  buildAuthorizedAssetUrl: vi.fn((u: string) => u),
  extractApiError: vi.fn((err: unknown, fallback = "error") => (err instanceof Error ? err.message : fallback)),
}));

import * as api from "@/api/webApi";
import CharactersView from "@/views/CharactersView.vue";
import type { CharacterLibraryItem, CharacterLibraryResponse } from "@/types/web";

const profile = () => ({
  identity: { age: "", profession: "", personality: "" },
  appearance: { hair: "", face: "", body: "" },
  wardrobe: { casual: "", formal: "", winter: "" },
  voice: { tts_id: "", pace: "", emotion: "" },
  props: { items: [] as string[] },
});

function item(over: Partial<CharacterLibraryItem>): CharacterLibraryItem {
  return {
    key: "su_wan",
    display_name: "苏晚",
    description: "",
    visual_tags: "long hair",
    profile: profile(),
    kind: "fictional",
    builtin: true,
    source_key: null,
    consent: null,
    usable: true,
    assets: [],
    enabled_count: 0,
    db_available: true,
    ...over,
  };
}

function lib(chars: CharacterLibraryItem[]): CharacterLibraryResponse {
  return {
    characters: chars,
    views: [{ value: "front", label: "正面" }],
    kinds: [
      { value: "fictional", label: "虚构角色" },
      { value: "real_person", label: "真人" },
    ],
    image_cost_cny: 0.2,
  };
}

describe("CharactersView", () => {
  beforeEach(() => vi.clearAllMocks());
  afterEach(() => setupLocale("zh"));

  it("shows Russian preset fields and preserves editable text when copied", async () => {
    await setupLocale("ru");
    const tags = "young Chinese woman, shoulder-length copper brown hair with air bangs, bright expressive eyes, shallow dimples, denim jacket over striped tee, playful and energetic, youthful sporty casual style";
    const preset = item({ key: "chen_xing", display_name: "陈星", visual_tags: tags });
    preset.profile.identity.profession = "短视频博主";
    preset.profile.props.items = ["运动相机", "运动饮料", "口袋零食", "潮牌帽子", "蓝牙耳机"];
    vi.mocked(api.fetchCharacterLibrary).mockResolvedValue(lib([preset]));
    const w = mount(CharactersView);
    await flushPromises();
    const values = () => w.findAll<HTMLInputElement>("input").map(i => i.element.value);
    expect(values()).toContain("Автор коротких видео");
    expect(values().join(" ")).toContain("Экшен-камера");
    expect(w.get<HTMLTextAreaElement>("#char-tags").element.value).toContain("Молодая китаянка");
    const mine = { ...preset, key: "c_0123456789", builtin: false, display_name: "陈星（副本）" };
    vi.mocked(api.copyCharacter).mockResolvedValue(mine);
    vi.mocked(api.fetchCharacterLibrary).mockResolvedValue(lib([preset, mine]));
    await w.get("[data-testid=copy-character]").trigger("click");
    await flushPromises();
    expect(api.copyCharacter).toHaveBeenCalledWith("chen_xing");
    expect(values()).toContain("短视频博主");
    expect(w.get<HTMLTextAreaElement>("#char-tags").element.value).toBe(tags);
  });

  it("examples are read-only; copy offers an editable version", async () => {
    vi.mocked(api.fetchCharacterLibrary).mockResolvedValue(lib([item({})]));
    const w = mount(CharactersView);
    await flushPromises();
    expect((w.get("[data-testid=char-name]").element as HTMLInputElement).disabled).toBe(true);
    expect(w.find("[data-testid=save-character]").exists()).toBe(false);
    expect(w.find("[data-testid=asset-upload]").exists()).toBe(false);

    const mine = item({ key: "c_0123456789", display_name: "苏晚（副本）", builtin: false });
    vi.mocked(api.copyCharacter).mockResolvedValue(mine);
    vi.mocked(api.fetchCharacterLibrary).mockResolvedValue(lib([item({}), mine]));
    await w.get("[data-testid=copy-character]").trigger("click");
    await flushPromises();
    expect(api.copyCharacter).toHaveBeenCalledWith("su_wan");
    expect((w.get("[data-testid=char-name]").element as HTMLInputElement).value).toBe("苏晚（副本）");
    expect(w.find("[data-testid=save-character]").exists()).toBe(true);
    expect(w.find("[data-testid=asset-upload]").exists()).toBe(true);
  });

  it("creates a character from the form", async () => {
    vi.mocked(api.fetchCharacterLibrary).mockResolvedValue(lib([item({})]));
    const created = item({ key: "c_aaaaaaaaaa", display_name: "小满", builtin: false });
    vi.mocked(api.createCharacter).mockResolvedValue(created);
    const w = mount(CharactersView);
    await flushPromises();
    await w.get("[data-testid=new-character]").trigger("click");
    await w.get("[data-testid=char-name]").setValue("小满");
    await w.get("[data-testid=char-tags]").setValue("short bob hair");
    vi.mocked(api.fetchCharacterLibrary).mockResolvedValue(lib([item({}), created]));
    await w.get("[data-testid=save-character]").trigger("click");
    await flushPromises();
    expect(api.createCharacter).toHaveBeenCalledWith(
      expect.objectContaining({ display_name: "小满", visual_tags: "short bob hair", kind: "fictional" }),
    );
    expect(w.get("[data-testid=char-notice]").text()).toContain("已创建「小满」");
  });

  it("a real person without consent shows the consent form and no generation", async () => {
    const person = item({ key: "c_bbbbbbbbbb", display_name: "王店长", builtin: false, kind: "real_person", usable: false });
    vi.mocked(api.fetchCharacterLibrary).mockResolvedValue(lib([item({}), person]));
    const w = mount(CharactersView);
    await flushPromises();
    expect(w.text()).toContain("待授权");
    expect(w.find("[data-testid=consent-panel]").exists()).toBe(true);
    expect(w.find("[data-testid=turnaround-panel]").exists()).toBe(false);
    const submit = w.get("[data-testid=consent-submit]");
    expect((submit.element as HTMLButtonElement).disabled).toBe(true);
    await w.get("[data-testid=consent-signer]").setValue("王某");
    await w.get("[data-testid=consent-scope]").setValue("本店抖音");
    await w.get("[data-testid=consent-confirm]").setValue(true);
    expect((submit.element as HTMLButtonElement).disabled).toBe(true); // still needs the file
  });
});
