import { existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick, reactive } from "vue";
import * as api from "@/api/effectsApi";
import server from "@/i18n/server.en";
import EffectReel from "@/components/home/EffectReel.vue";
import EffectsView from "@/views/EffectsView.vue";

const route = reactive<{ query: Record<string, string> }>({ query: {} });
const go = ({ query = {} }: { query?: Record<string, string> }) => { route.query = query; };
vi.mock("vue-router", () => ({
  useRoute: () => route,
  useRouter: () => ({ push: go, replace: go }),
  RouterLink: { props: ["to"], template: "<a :data-to='JSON.stringify(to)'><slot /></a>" },
}));
vi.mock("@/api/effectsApi");
vi.mock("@/api/ecomApi", () => ({ listProducts: async () => [], filesToPayload: async (f: File[]) => f.map((x) => ({ filename: x.name, data_base64: "x" })) }));
vi.mock("@/api/webApi", () => ({
  extractApiError: (e: Error) => e.message, buildAuthorizedAssetUrl: (u: string) => u, productImageUrl: () => "",
  fetchCharacterLibrary: async () => ({ characters: [] }), listMaterials: async () => [],
}));

const provider = (name: string, two_images: boolean, prices: Record<string, number>, available = true) =>
  ({ name, label: name, available, price_verified: true, native_audio: "none", two_images, prices });
const catalog = {
  categories: [{ id: "light", title: "光效氛围" }, { id: "transition", title: "转场" }],
  templates: [
    { id: "neon", category: "light", title: "霓虹夜色", hint: "", two_images: false },
    { id: "burn", category: "transition", title: "燃烧转场", hint: "", two_images: true },
  ],
  providers: [provider("kling", false, { "5": 1.5, "10": 3 }), provider("kling3", true, { "5": 3, "7": 4.2 }), provider("off", true, { "5": 1 }, false)],
  default_provider: "kling",
  fake_mode: false,
};
const job = (over: Partial<api.EffectJob> = {}): api.EffectJob => ({
  id: "fx_1", template_id: "neon", title: "霓虹夜色", note: "", provider: "kling", duration_sec: 5, aspect_ratio: "9:16", price_cny: 1.5, cost_cny: 0,
  status: "done", status_label: "已完成", error: "", warnings: [], two_images: false, resumable: false, retry_cny: 1.5, maybe_charged: false,
  image_urls: ["/i0"], video_url: "/v", download_url: "/v?download=1", created_at: "", ...over,
});

async function page() {
  const w = mount(EffectsView);
  await flushPromises();
  return w;
}
async function choose(w: Awaited<ReturnType<typeof page>>, slot: number, file = new File(["x"], "a.png", { type: "image/png" })) {
  const input = w.findAll('[data-testid="effect-maker"] input[type="file"]')[slot];
  Object.defineProperty(input.element, "files", { value: [file], configurable: true });
  await input.trigger("change");
}

beforeEach(() => {
  setActivePinia(createPinia());
  route.query = {};
  vi.mocked(api.fetchEffectCatalog).mockResolvedValue(catalog);
  vi.mocked(api.listEffectJobs).mockReset().mockResolvedValue([]);
  vi.mocked(api.createEffect).mockReset().mockResolvedValue(job({ status: "queued" }));
  vi.mocked(api.retryEffect).mockReset().mockResolvedValue(job());
  URL.createObjectURL = () => "blob:x";
  URL.revokeObjectURL = () => undefined;
});

describe("特效短片", () => {
  it("每个模板都有动态预览、剧照和英文名", () => {
    const yaml = readFileSync(resolve(__dirname, "../../../config/effect_templates.yaml"), "utf8");
    const ids = [...yaml.matchAll(/^ {2}- id: (\w+)/gm)].map((m) => m[1]);
    expect(ids).toHaveLength(24);
    for (const id of ids) for (const ext of ["mp4", "webp"]) expect(existsSync(resolve(__dirname, `../assets/effects/${id}.${ext}`)), id).toBe(true);
    for (const m of yaml.matchAll(/^ {4}(?:title|hint): (.+)$/gm)) expect((server as Record<string, string>)[m[1]], m[1]).toBeTruthy();
  });

  it("按分类筛选", async () => {
    const w = await page();
    expect(w.findAll('[data-testid="effect-wall"] > button')).toHaveLength(2);
    await w.findAll(".tab")[2].trigger("click");
    expect(w.findAll('[data-testid="effect-wall"] > button').map((b) => b.attributes("data-testid"))).toEqual(["effect-burn"]);
  });

  it("放好图才能生成，确认价格后才提交", async () => {
    const w = await page();
    await w.get('[data-testid="effect-neon"]').trigger("click");
    const make = w.get('[data-testid="effect-make"]');
    expect(make.text()).toBe("生成 · ¥1.50");
    expect(make.attributes("disabled")).toBeDefined();
    await choose(w, 0);
    await w.get("form").trigger("submit");
    expect(make.text()).toBe("确认生成 · ¥1.50");
    expect(api.createEffect).not.toHaveBeenCalled();
    // 换了时长就是另一个价格，要重新确认
    await w.findAll(".choice").find((b) => b.text() === "10 秒")!.trigger("click");
    await nextTick();
    expect(make.text()).toBe("生成 · ¥3.00");
    await w.get("form").trigger("submit");
    await w.get("form").trigger("submit");
    await flushPromises();
    expect(api.createEffect).toHaveBeenCalledWith(expect.objectContaining({ template_id: "neon", provider: "kling", duration_sec: 10, agreed_cny: 3 }));
    expect(w.find('[data-testid="effect-maker"]').exists()).toBe(false);
    w.unmount();
  });

  it("转场要两张图，只列能指定结尾画面的可用模型", async () => {
    route.query = { use: "burn" };
    const w = await page();
    expect(w.findAll("#effect-model option").map((o) => o.text())).toEqual(["kling3"]);
    await choose(w, 0);
    expect(w.get('[data-testid="effect-make"]').attributes("disabled")).toBeDefined();
    await choose(w, 1);
    expect(w.get('[data-testid="effect-make"]').attributes("disabled")).toBeUndefined();
  });

  it("不收不支持的文件", async () => {
    route.query = { use: "neon" };
    const w = await page();
    await choose(w, 0, new File(["x"], "a.gif", { type: "image/gif" }));
    expect(w.get('[data-testid="effect-error"]').text()).toContain("只支持");
  });

  it("失败重试要再确认一次价格，已提交的直接取回", async () => {
    vi.mocked(api.listEffectJobs).mockResolvedValue([job({ status: "failed", resumable: true, video_url: "" }), job({ id: "fx_2", status: "pending", resumable: true, retry_cny: 0, video_url: "" })]);
    const w = await page();
    const [failed, pending] = w.findAll('[data-testid="effect-retry"]');
    await failed.trigger("click");
    expect(api.retryEffect).not.toHaveBeenCalled();
    expect(failed.text()).toBe("确认再花 ¥1.50");
    await failed.trigger("click");
    await flushPromises();
    expect(api.retryEffect).toHaveBeenCalledWith("fx_1", 1.5);
    await pending.trigger("click");
    await flushPromises();
    expect(api.retryEffect).toHaveBeenLastCalledWith("fx_2", 0);
  });

  it("首页的效果带直接带去套用", async () => {
    const w = mount(EffectReel);
    await flushPromises();
    expect(w.get("a").attributes("data-to")).toBe(JSON.stringify({ name: "effects", query: { use: "neon" } }));
    vi.mocked(api.fetchEffectCatalog).mockRejectedValueOnce(new Error("x"));
    const none = mount(EffectReel);
    await flushPromises();
    expect(none.find("section").exists()).toBe(false);
  });
});
