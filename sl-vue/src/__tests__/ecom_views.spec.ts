import { flushPromises, mount } from "@vue/test-utils";
import { createPinia } from "pinia";
import { useAuthStore } from "@/stores/auth";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const push = vi.fn();
const query: Record<string, string> = {};
const mode = vi.hoisted(() => ({ DESKTOP_MODE: false }));
vi.mock("@/desktop/mode", () => mode);
vi.mock("vue-router", () => ({
  useRouter: () => ({ push }),
  useRoute: () => ({ query }),
  RouterLink: { props: ["to"], template: "<a :href=\"to\"><slot /></a>" },
}));

vi.mock("@/api/ecomApi", () => ({
  fetchEcomOptions: vi.fn(),
  createEcomJob: vi.fn(),
  fetchEcomJob: vi.fn(),
  resumeEcomJob: vi.fn(),
  listEcomJobs: vi.fn(),
  filesToPayload: vi.fn(async (files: File[]) => files.map((f) => ({ filename: f.name, data_base64: "data:x" }))),
  listProducts: vi.fn(async () => []),
  listBrandKits: vi.fn(async () => ({ brand_kits: [], logo_positions: [] })),
  applyJobBrand: vi.fn(),
  setJobOfferCard: vi.fn(),
  draftOfferPoints: vi.fn(),
  saveJobAsProduct: vi.fn(),
}));
vi.mock("@/api/webApi", () => ({
  buildAuthorizedAssetUrl: vi.fn((u: string) => u),
  extractApiError: vi.fn((err: unknown, fallback = "error") => (err instanceof Error ? err.message : fallback)),
}));

import EcomBrandView from "@/views/ecom/EcomBrandView.vue";
import { setupLocale } from "@/i18n";
import * as ecomApi from "@/api/ecomApi";
import EcomNewJobView from "@/views/ecom/EcomNewJobView.vue";
import EcomJobView from "@/views/ecom/EcomJobView.vue";
import { ecomStatusClass, isEcomJobActive, type EcomJobDetail } from "@/types/ecom";

const OPTIONS = {
  video_providers: [
    { name: "kling", label: "可灵 2.5", available: true, price_verified: true, cost_cny_per_sec: 0.3 },
    { name: "fliq", label: "Seedance 2.5（Fliq）", available: false, price_verified: false, cost_cny_per_sec: 0.5 },
  ],
  default_video_provider: "kling",
  categories: [{ value: "", label: "自动判断" }],
  default_budget_cny: 15,
  max_budget_cny: 50,
  max_images: 6,
  fake_mode: true,
};

function detail(over: Partial<EcomJobDetail> = {}): EcomJobDetail {
  return {
    job_id: "web-1",
    source: "web",
    status: "done",
    status_label: "已完成",
    resumable: false,
    title: "冲锋裤",
    created_at: "2026-12-15T10:00:00+00:00",
    updated_at: "2026-12-15T10:05:00+00:00",
    cover_url: "/c",
    duration_sec: 20,
    cost: { total: 3.2, budget: 15, items: [{ kind: "video", amount: 2.4, note: "镜头 1" }] },
    error: "",
    spec: {},
    progress: { stages: [{ key: "understand", label: "理解商品", done: true, detail: "" }], percent: 100, current: "" },
    playbook: "apparel",
    compliance_flags: [],
    claims_removed: [],
    asset_warnings: ["第 1 张图抹掉 2 处贴纸"],
    video_problems: [],
    shots: [{ index: 1, role: "hook", type: "motion", narration: "秋冬必备" }],
    video_url: "/v",
    download_url: "/v?download=1",
    image_urls: ["/i/0"],
    ...over,
  };
}

beforeEach(() => {
  vi.mocked(ecomApi.fetchEcomOptions).mockResolvedValue(OPTIONS);
  globalThis.URL.createObjectURL = vi.fn(() => "blob:x");
  globalThis.URL.revokeObjectURL = vi.fn();
});
afterEach(() => {
  mode.DESKTOP_MODE = false;
  vi.clearAllMocks();
  return setupLocale("zh");
});

describe("ecom status helpers", () => {
  it("marks queued and running as active", () => {
    expect(isEcomJobActive("queued")).toBe(true);
    expect(isEcomJobActive("done")).toBe(false);
    expect(ecomStatusClass("nope")).toContain("neutral");
  });
});

describe("EcomNewJobView", () => {
  it("needs a title and an image, then submits and opens the job", async () => {
    vi.mocked(ecomApi.createEcomJob).mockResolvedValue(detail({ status: "queued" }));
    const wrapper = mount(EcomNewJobView);
    await flushPromises();
    expect(wrapper.text()).toContain("假管线模式");
    const submit = wrapper.get('[data-testid="ecom-submit"]');
    expect(submit.attributes("disabled")).toBeDefined();

    await wrapper.get('[data-testid="ecom-title"]').setValue("冲锋裤");
    const input = wrapper.get('[data-testid="ecom-images"]');
    const file = new File([new Uint8Array([1, 2, 3])], "pants.png", { type: "image/png" });
    Object.defineProperty(input.element, "files", { value: [file], configurable: true });
    await input.trigger("change");
    expect(submit.attributes("disabled")).toBeUndefined();

    await wrapper.get("form").trigger("submit");
    await flushPromises();
    const payload = vi.mocked(ecomApi.createEcomJob).mock.calls[0][0];
    expect(payload.title).toBe("冲锋裤");
    expect(payload.budget_cny).toBe(15);
    expect(payload.provider).toBeNull();
    expect(payload).toMatchObject({ guided: true, target_sec: 30 });
    expect(payload.images).toEqual([{ filename: "pants.png", data_base64: "data:x" }]);
    expect(push).toHaveBeenCalledWith({ name: "ecom-job", params: { id: "web-1" } });
  });

  it("rejects unsupported files without adding them", async () => {
    const wrapper = mount(EcomNewJobView);
    await flushPromises();
    const input = wrapper.get('[data-testid="ecom-images"]');
    const gif = new File([new Uint8Array([1])], "a.gif", { type: "image/gif" });
    Object.defineProperty(input.element, "files", { value: [gif], configurable: true });
    await input.trigger("change");
    expect(wrapper.get('[data-testid="ecom-error"]').text()).toContain("jpg / png / webp");
  });

  it("shows unconfigured providers as disabled", async () => {
    const wrapper = mount(EcomNewJobView);
    await flushPromises();
    const fliq = wrapper.findAll("option").find((o) => o.text().includes("Fliq"));
    expect(fliq?.attributes("disabled")).toBeDefined();
    expect(fliq?.text()).toContain("未配置密钥");
  });
});

describe("EcomJobView", () => {
  it("plays the finished video and lists warnings and cost", async () => {
    vi.mocked(ecomApi.fetchEcomJob).mockResolvedValue(detail());
    const wrapper = mount(EcomJobView, { props: { id: "web-1" } });
    await flushPromises();
    expect(wrapper.get('[data-testid="ecom-video"]').attributes("src")).toBe("/v");
    expect(wrapper.text()).toContain("抹掉 2 处贴纸");
    expect(wrapper.text()).toContain("¥3.20");
    expect(wrapper.find('[data-testid="ecom-resume"]').exists()).toBe(false);
  });

  it("offers resume for a failed job", async () => {
    vi.mocked(ecomApi.fetchEcomJob).mockResolvedValue(
      detail({ status: "failed", status_label: "失败", resumable: true, error: "TTS 超时", video_url: "" }),
    );
    vi.mocked(ecomApi.resumeEcomJob).mockResolvedValue(detail({ status: "done" }));
    const wrapper = mount(EcomJobView, { props: { id: "web-1" } });
    await flushPromises();
    expect(wrapper.text()).toContain("TTS 超时");
    await wrapper.get('[data-testid="ecom-resume"]').trigger("click");
    await flushPromises();
    expect(ecomApi.resumeEcomJob).toHaveBeenCalledWith("web-1");
    expect(wrapper.get('[data-testid="ecom-status"]').text()).toBe("已完成");
  });

  it.each([false, true])("shows the unconfirmed voice session without a resume action (resumable=%s)", async resumable => {
    const error = "镜头 1 的配音会话 session-two 结果未确认，已暂停重发，请核对供应商记录、干声和费用";
    vi.mocked(ecomApi.fetchEcomJob).mockResolvedValue(detail({
      status: "failed", status_label: "失败", resumable, voice_pending: true, error, video_url: "",
    }));
    const w = mount(EcomJobView, { props: { id: "web-1" } });
    await flushPromises();
    const warning = w.get('[data-testid="ecom-voice-pending"]').text();
    expect(warning).toContain("web-1");
    expect(warning).toContain(error);
    expect(w.text()).not.toMatch(/继续生成|不会重复扣费|请重试/);
    expect(w.find('[data-testid="ecom-resume"]').exists()).toBe(false);
    expect(ecomApi.resumeEcomJob).not.toHaveBeenCalled();
    w.unmount();
  });

  it.each(["pending", "offline", "conflict"])("rechecks a stale resume before sending and after conflicts (%s)", async mode => {
    const old = detail({ status: "failed", resumable: true });
    const pending = detail({ status: "failed", voice_pending: true });
    const read = vi.mocked(ecomApi.fetchEcomJob).mockResolvedValueOnce(old);
    if (mode === "offline") read.mockRejectedValueOnce(new Error("offline"));
    if (mode === "conflict") {
      read.mockResolvedValueOnce(old);
      vi.mocked(ecomApi.resumeEcomJob).mockRejectedValueOnce({ response: { status: 409 } });
    }
    if (mode !== "offline") read.mockResolvedValueOnce(pending);
    const w = mount(EcomJobView, { props: { id: "web-1" } });
    await flushPromises();
    await w.get('[data-testid="ecom-resume"]').trigger("click");
    await flushPromises();
    expect(ecomApi.resumeEcomJob).toHaveBeenCalledTimes(mode === "conflict" ? 1 : 0);
    expect(read).toHaveBeenCalledTimes(mode === "conflict" ? 3 : 2);
    if (mode !== "offline") {
      expect(w.find('[data-testid="ecom-voice-pending"]').exists()).toBe(true);
      expect(w.find('[data-testid="ecom-resume"]').exists()).toBe(false);
    }
    w.unmount();
  });

  it("does not carry an in-flight resume into another job awaiting voice verification", async () => {
    let complete!: (value: EcomJobDetail) => void;
    vi.mocked(ecomApi.fetchEcomJob)
      .mockResolvedValueOnce(detail({ status: "failed", resumable: true }))
      .mockResolvedValueOnce(detail({ status: "failed", resumable: true }))
      .mockResolvedValueOnce(detail({ job_id: "web-2", status: "failed", voice_pending: true }));
    vi.mocked(ecomApi.resumeEcomJob).mockReturnValueOnce(new Promise(resolve => { complete = resolve; }));
    const w = mount(EcomJobView, { props: { id: "web-1" } });
    await flushPromises();
    await w.get('[data-testid="ecom-resume"]').trigger("click");
    await flushPromises();
    await w.setProps({ id: "web-2" });
    await flushPromises();
    complete(detail({ status: "failed", resumable: true }));
    await flushPromises();
    const warning = w.get('[data-testid="ecom-voice-pending"]').text();
    expect(warning).toContain("web-2");
    expect(warning).toContain("请核对服务商记录");
    expect(w.find('[data-testid="ecom-resume"]').exists()).toBe(false);
    expect(ecomApi.resumeEcomJob).toHaveBeenCalledTimes(1);
    expect(ecomApi.resumeEcomJob).toHaveBeenCalledWith("web-1");
    w.unmount();
  });
});

const PRODUCT = {
  id: "p_0123456789",
  title: "便携榨汁杯",
  details: "无线充电",
  price: "¥59",
  price_note: "到手价",
  cta: "点击下方小黄车",
  category: "hard_goods",
  selling_points: [],
  appearance: "",
  source_job_id: null,
  image_count: 2,
  image_urls: ["/p/0", "/p/1"],
  created_at: "",
  updated_at: "",
};

const KIT = {
  id: "b_0123456789",
  name: "满杯",
  logo_position: "top_right" as const,
  logo_scale: 0.18,
  logo_opacity: 0.9,
  color: "#ffd400",
  slogan: "好喝不贵",
  end_card: true,
  end_card_sec: 2,
  is_default: true,
  has_logo: true,
  logo_url: "/l",
  preview_url: "/pv",
  created_at: "",
  updated_at: "",
};

describe("Russian product video UI", () => {
  beforeEach(() => setupLocale("ru"));

  it("uses localized defaults that fit the offer card and keeps saved product copy", async () => {
    vi.mocked(ecomApi.fetchEcomOptions).mockResolvedValueOnce({
      ...OPTIONS, video_providers: [{ ...OPTIONS.video_providers[0], label: "可灵 3.0" }],
    });
    vi.mocked(ecomApi.listProducts).mockResolvedValueOnce([PRODUCT]);
    const w = mount(EcomNewJobView);
    await flushPromises();
    expect(w.text()).toContain("По умолчанию (Kling 3.0)");
    const fields = () => w.findAll<HTMLInputElement>('input[maxlength="20"]').map(i => i.element.value);
    expect(fields()).toEqual(["", "Итоговая цена", "Нажмите на корзину"]);
    await w.get("[data-testid=offer-toggle]").setValue(true);
    expect(fields().slice(-2)).toEqual(["Итоговая цена", "Нажмите на корзину"]);
    expect(fields().every(s => s.length <= 20)).toBe(true);
    await w.get("[data-testid=ecom-product]").setValue(PRODUCT.id);
    expect(fields().slice(1, 3)).toEqual([PRODUCT.price_note, PRODUCT.cta]);
  });

  it("translates the stage in the preview, asset warnings and itemized costs", async () => {
    vi.mocked(ecomApi.fetchEcomJob).mockResolvedValueOnce(detail({
      status: "running", video_url: "", download_url: "",
      progress: { current: "写带货脚本", stages: [], percent: 20 },
      cost: { items: [
        { kind: "video", amount: 0.6, note: "shot3 图生视频 第2次（实际，预估 ¥0.75）" },
        { kind: "tts", amount: 0.1 },
      ] },
      asset_warnings: ["第 1 张图有 2 处角标/贴纸/文字，已自动抹掉"],
    }));
    const w = mount(EcomJobView, { props: { id: "web-1" } });
    await flushPromises();
    expect(w.text()).toContain("Пишем сценарий ролика о товаре…");
    expect(w.text()).toContain("Кадр 3 · Видео по фото, попытка 2");
    expect(w.get("table").text()).toContain("Озвучка");
    expect(w.text()).toContain("Автоматически удалено");
    expect(w.text()).toContain("秋冬必备");
    w.unmount();
  });

  it("keeps every session number in a Russian pending voice warning", async () => {
    vi.mocked(ecomApi.fetchEcomJob).mockResolvedValueOnce(detail({
      status: "failed", voice_pending: true,
      error: "镜头 1 的配音会话 aaa、镜头 2 的配音会话 bbb 结果未确认，已暂停重发，请核对供应商记录、干声和费用",
    }));
    const w = mount(EcomJobView, { props: { id: "web-1" } });
    await flushPromises();
    const notice = w.get("[data-testid=ecom-voice-pending]").text();
    expect(notice).toContain("Кадр 1, сеанс озвучки aaa, Кадр 2, сеанс озвучки bbb");
    expect(notice).not.toMatch(/\p{Script=Han}/u);
  });

  it("labels the brand preview when there is no end card", async () => {
    vi.mocked(ecomApi.listBrandKits).mockResolvedValueOnce({ brand_kits: [{ ...KIT, end_card: false }], logo_positions: [] });
    const w = mount(EcomBrandView);
    await flushPromises();
    expect(w.text()).toContain("Кадр ролика");
    expect(w.text()).toContain("Без финальной заставки");
    expect(w.get("img").attributes("alt")).toBe("Логотип бренда");
  });
});

describe("EcomNewJobView with the merchant library", () => {
  afterEach(() => {
    delete query.product;
  });

  it("uses a saved product's photos and preselects the default brand kit", async () => {
    query.product = PRODUCT.id;
    vi.mocked(ecomApi.listProducts).mockResolvedValue([PRODUCT]);
    vi.mocked(ecomApi.listBrandKits).mockResolvedValue({ brand_kits: [KIT], logo_positions: [] });
    vi.mocked(ecomApi.createEcomJob).mockResolvedValue(detail({ status: "queued" }));
    const wrapper = mount(EcomNewJobView);
    await flushPromises();

    expect((wrapper.get('[data-testid="ecom-title"]').element as HTMLInputElement).value).toBe("便携榨汁杯");
    expect(wrapper.findAll('[data-testid="ecom-product-images"] img')).toHaveLength(2);
    expect(wrapper.find('[data-testid="ecom-images"]').exists()).toBe(false);
    expect((wrapper.get('[data-testid="ecom-brand"]').element as HTMLSelectElement).value).toBe(KIT.id);
    expect(wrapper.get('[data-testid="ecom-submit"]').attributes("disabled")).toBeUndefined();

    await wrapper.get("form").trigger("submit");
    await flushPromises();
    const payload = vi.mocked(ecomApi.createEcomJob).mock.calls[0][0];
    expect(payload.product_id).toBe(PRODUCT.id);
    expect(payload.images).toEqual([]);
    expect(payload.brand_kit_id).toBe(KIT.id);
    expect(payload.price).toBe("¥59");
  });

  it("works without products or brand kits", async () => {
    vi.mocked(ecomApi.listProducts).mockRejectedValue(new Error("down"));
    vi.mocked(ecomApi.listBrandKits).mockRejectedValue(new Error("down"));
    const wrapper = mount(EcomNewJobView);
    await flushPromises();
    expect(wrapper.find('[data-testid="ecom-product"]').exists()).toBe(false);
    expect(wrapper.find('[data-testid="ecom-images"]').exists()).toBe(true);
    expect(wrapper.find('[data-testid="ecom-error"]').exists()).toBe(false);
  });
});

describe("EcomJobView brand & product actions", () => {
  it("re-brands a finished video and saves the product", async () => {
    vi.mocked(ecomApi.fetchEcomJob).mockResolvedValue(detail());
    vi.mocked(ecomApi.listBrandKits).mockResolvedValue({ brand_kits: [KIT], logo_positions: [] });
    const branded = detail({
      branded: { kit_id: KIT.id, kit_name: "满杯", applied_at: "2026-12-16T10:00:00+00:00" },
      original_video_url: "/v?original=1",
    });
    vi.mocked(ecomApi.applyJobBrand).mockResolvedValue(branded);
    vi.mocked(ecomApi.saveJobAsProduct).mockResolvedValue(PRODUCT);
    const wrapper = mount(EcomJobView, { props: { id: "web-1" } });
    await flushPromises();

    const apply = wrapper.get('[data-testid="ecom-brand-apply"]');
    expect(apply.attributes("disabled")).toBeDefined(); // nothing changed yet
    await wrapper.get('[data-testid="ecom-brand-choice"]').setValue(KIT.id);
    await apply.trigger("click");
    await flushPromises();
    expect(ecomApi.applyJobBrand).toHaveBeenCalledWith("web-1", KIT.id);
    expect(wrapper.get('[data-testid="ecom-video"]').attributes("src")).toContain("/v?v=");
    expect(wrapper.find('[data-testid="ecom-original"]').exists()).toBe(true);

    await wrapper.get('[data-testid="ecom-save-product"]').trigger("click");
    await flushPromises();
    expect(ecomApi.saveJobAsProduct).toHaveBeenCalledWith("web-1");
    expect(wrapper.get('[data-testid="ecom-notice"]').text()).toContain("已存入商品库");
    expect(wrapper.get('[data-testid="ecom-save-product"]').attributes("disabled")).toBeDefined();
  });

  it("hides the brand panel until the video is done", async () => {
    vi.mocked(ecomApi.fetchEcomJob).mockResolvedValue(detail({ status: "running", video_url: "" }));
    const wrapper = mount(EcomJobView, { props: { id: "web-1" } });
    await flushPromises();
    expect(wrapper.find('[data-testid="ecom-brand-panel"]').exists()).toBe(false);
    wrapper.unmount();
  });
});

describe("offer card", () => {
  const CARD = {
    name: "榨汁杯",
    points: [{ key: "6 叶刀头", text: "打得更细" }],
    price: "199",
    note: "到手价",
    cta: "点击下方小黄车",
  };

  it("drafts points, asks for a price, then sends the card with the job", async () => {
    vi.mocked(ecomApi.createEcomJob).mockClear();
    vi.mocked(ecomApi.createEcomJob).mockResolvedValue(detail({ status: "queued" }));
    vi.mocked(ecomApi.draftOfferPoints).mockResolvedValue({ name: CARD.name, points: CARD.points });
    const wrapper = mount(EcomNewJobView);
    await flushPromises();
    await wrapper.get('[data-testid="ecom-title"]').setValue("便携榨汁杯");
    const input = wrapper.get('[data-testid="ecom-images"]');
    Object.defineProperty(input.element, "files", { value: [new File(["x"], "a.png", { type: "image/png" })], configurable: true });
    await input.trigger("change");
    await wrapper.get('[data-testid="offer-toggle"]').setValue(true);
    expect(wrapper.get('[data-testid="ecom-submit"]').attributes("disabled")).toBeDefined();
    await wrapper.get('[data-testid="offer-draft"]').trigger("click");
    await flushPromises();
    expect((wrapper.get('[data-testid="offer-key-0"]').element as HTMLInputElement).value).toBe("6 叶刀头");
    expect(wrapper.get('[data-testid="ecom-submit"]').attributes("disabled")).toBeDefined(); // 价格只能由人填
    await wrapper.get('[data-testid="offer-price"]').setValue("199");
    await wrapper.get("form").trigger("submit");
    await flushPromises();
    const sent = vi.mocked(ecomApi.createEcomJob).mock.calls[0][0].offer_card;
    expect(sent?.price).toBe("199");
    expect(sent?.points[0]).toEqual(CARD.points[0]);
    wrapper.unmount();
  });

  it("is off, with the reason, where cards cannot be rendered", async () => {
    vi.mocked(ecomApi.fetchEcomOptions).mockResolvedValue({
      ...OPTIONS,
      offer_card: { unavailable: "价格卡需要服务器装有 Chrome", seconds: 5 },
    });
    const wrapper = mount(EcomNewJobView);
    await flushPromises();
    expect(wrapper.get('[data-testid="offer-toggle"]').attributes("disabled")).toBeDefined();
    expect(wrapper.text()).toContain("价格卡需要服务器装有 Chrome");
    wrapper.unmount();
  });

  it("hides price card controls on both desktop pages, including completed jobs", async () => {
    mode.DESKTOP_MODE = true;
    vi.mocked(ecomApi.fetchEcomJob).mockResolvedValue(detail());
    const form = mount(EcomNewJobView);
    const job = mount(EcomJobView, { props: { id: "web-1" } });
    await flushPromises();
    expect(form.find('[data-testid="offer-toggle"]').exists()).toBe(false);
    expect(job.text()).toContain("冲锋裤");
    expect(job.find('[data-testid="offer-panel"]').exists()).toBe(false);
    expect(job.find('[data-testid="offer-open"]').exists()).toBe(false);
    form.unmount();
    job.unmount();
  });

  it("refreshes desktop spending once when a running job finishes", async () => {
    mode.DESKTOP_MODE = true;
    const pinia = createPinia();
    const load = vi.spyOn(useAuthStore(pinia), "load").mockResolvedValue(true);
    vi.mocked(ecomApi.fetchEcomJob)
      .mockResolvedValueOnce(detail({ status: "running" }))
      .mockResolvedValueOnce(detail());
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    const job = mount(EcomJobView, { props: { id: "web-1" }, global: { plugins: [pinia] } });
    try {
      await flushPromises();
      expect(load).not.toHaveBeenCalled();
      await vi.advanceTimersByTimeAsync(3000);
      expect(load).toHaveBeenCalledTimes(1);
    } finally {
      job.unmount();
      vi.useRealTimers();
    }
  });

  it("changes the card of a finished video and shows a failed render", async () => {
    const state = { spec: CARD, status: "failed" as const, error: "渲染失败，请重试", applied: true, updated_at: "t1" };
    vi.mocked(ecomApi.fetchEcomJob).mockResolvedValue(detail({ offer_card: state, spec: { price: "¥199.0" } }));
    vi.mocked(ecomApi.setJobOfferCard).mockResolvedValue(
      detail({ offer_card: { ...state, status: "rendering", error: "" } }),
    );
    const wrapper = mount(EcomJobView, { props: { id: "web-1" } });
    await flushPromises();
    expect(wrapper.text()).toContain("价格卡：渲染失败，请重试");
    await wrapper.get('[data-testid="offer-open"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-testid="offer-price-clash"]').exists()).toBe(false);
    await wrapper.get('[data-testid="offer-price"]').setValue("159");
    expect(wrapper.get('[data-testid="offer-price-clash"]').text()).toContain("¥199.0");
    await wrapper.get('[data-testid="offer-save"]').trigger("click");
    await flushPromises();
    expect(vi.mocked(ecomApi.setJobOfferCard).mock.calls[0][1]?.price).toBe("159");
    expect(wrapper.get('[data-testid="offer-state"]').text()).toBe("渲染中…");
    wrapper.unmount();
  });
});
