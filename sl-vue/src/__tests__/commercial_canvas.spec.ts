import { clip, replaceInside } from "@/components/commercial/captionTiming";
import { enableAutoUnmount, flushPromises, mount, RouterLinkStub, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Order } from "@/api/merchant";
import type { Version } from "@/api/commercial";
import type { EcomJobDetail } from "@/types/ecom";
import { useAuthStore } from "@/stores/auth";
import { setWebToken } from "@/api/token";
import CommercialCanvasView from "@/views/CommercialCanvasView.vue";
import CanvasTransfer from "@/components/commercial/CanvasTransfer.vue";
import EcomCanvas from "@/components/commercial/EcomCanvas.vue";
import { locate, priceNotice, problem } from "@/components/commercial/labels";
import router from "@/router";
import { setupLocale } from "@/i18n";

const { get, post, push } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), push: vi.fn() }));
vi.mock("@/api/client", () => ({ default: { get, post } }));
vi.mock("vue-router", async original => ({
  ...await original<typeof import("vue-router")>(), useRouter: () => ({ push }),
}));
enableAutoUnmount(afterEach);
const global = { stubs: { RouterLink: RouterLinkStub } };
const scope = { workspace_id: "shop", actor_id: "editor" };
const id = "MC123456789ABCDE";
const jobId = "web-a-complete-job-id-not-truncated";
const identity = { ...scope, order_id: "O1" };
const order = {
  ...scope, id: "O1", revision: 7, fields: { product: "桂花拿铁" },
  grants: [
    { kind: "manual", selected: true, id: "G1", name: "成片许可", effective: ["production"] },
    { kind: "manual", selected: true, id: "G2", name: "已撤回", effective: ["review"] },
  ],
} as Order;
const job = {
  job_id: jobId, title: "桂花拿铁", status: "done", source: "web",
  branded: { kit_name: "桂花店" }, offer_card: { applied: true },
} as EcomJobDetail;
const asset = (id: string) => ({ id, size: 10, sha256: "d".repeat(64), mime_type: "video/mp4" });
function version(): Version {
  return {
    ...identity, project_id: id, available: true, version: 1, parent_version: null, title: job.title,
    source_id: "source", job_id: jobId, brief_version: 3, request_id: "", variant: "branded",
    mode: "shots", has_audio: true, has_card: true, has_brand: true, final: "final",
    duration_ms: 17000, fingerprint: "a".repeat(64), warnings: [],
    assets: { final: asset("F"), frame: asset("S1F"), clip: asset("S2V"), voice: asset("S2A") },
    shots: [
      { shot_id: "S1", index: 1, type: "hook", role: "", start_ms: 0, end_ms: 3000, duration_ms: 3000,
        frame: "frame", clip: null, audio: null, missing: ["clip", "audio"], narration: "开场", onscreen_text: "" },
      { shot_id: "S2", index: 2, type: "product", role: "", start_ms: 3000, end_ms: 10400, duration_ms: 7400,
        frame: null, clip: "clip", audio: "voice", missing: ["frame"], narration: "倒奶", onscreen_text: "第二镜" },
    ],
    timeline: [
      { kind: "shot", start_ms: 0, end_ms: 3000, shot_id: "S1", estimated: true },
      { kind: "shot", start_ms: 3000, end_ms: 9800, shot_id: "S2" },
      { kind: "freeze", start_ms: 9800, end_ms: 10000, shot_id: "S2" },
      { kind: "mixed", start_ms: 10000, end_ms: 10400, shot_id: "S2" },
      { kind: "card", start_ms: 10400, end_ms: 15000 },
      { kind: "brand", start_ms: 15000, end_ms: 17000 },
    ],
  };
}
const state = (versions: Version[] = []) => ({
  ...identity, revision: 7, brief_version: 3, brief_status: "confirmed", versions,
});
const check = () => ({ ...version(), existing_project_id: null, preview_hash: "p".repeat(64), incremental_cny: "0.00" });
const tid = (name: string) => '[data-testid="canvas-' + name + '"]';
function later<T>() {
  let finish!: (value: T) => void;
  const promise = new Promise<T>(resolve => { finish = resolve; });
  return { promise, finish };
}
async function open(pinned = true) {
  const w = mount(CanvasTransfer, { props: { order, job: pinned ? job : undefined }, global });
  await flushPromises();
  return w;
}
async function click(w: VueWrapper, name: string) {
  await w.get(tid(name)).trigger("click");
  await flushPromises();
}
const create = vi.fn();
const revoke = vi.fn();
beforeEach(() => {
  vi.resetAllMocks();
  sessionStorage.clear();
  setWebToken("session-for-test");
  setActivePinia(createPinia());
  useAuthStore().me = { user_id: "editor", workspace: { id: "shop", name: "店" }, merchant_enabled: true,
    ecom_canvas_enabled: true, via_token: false, username: "staff", is_admin: false, display_name: "staff" };
  create.mockImplementation(() => "blob:media-" + create.mock.calls.length);
  Object.defineProperty(URL, "createObjectURL", { configurable: true, value: create });
  Object.defineProperty(URL, "revokeObjectURL", { configurable: true, value: revoke });
  get.mockImplementation(async (url: string) => {
    if (url.endsWith("/versions")) return { data: state() };
    if (url.endsWith("/orders/" + order.id)) return { data: order };
    if (url.endsWith("/orders")) return { data: { ...scope, orders: [order] } };
    if (url.endsWith("/jobs")) return { data: { jobs: [job, { ...job, job_id: "unknown", source: "cli" }] } };
    if (url.endsWith("/jobs/" + jobId)) return { data: job };
    if (url.includes("/media/")) return { data: new Blob(["media"]) };
    if (url.endsWith("/projects/" + id)) return { data: version() };
    throw Error("Unexpected GET " + url);
  });
  post.mockImplementation(async (url: string, body: object) => ({
    data: url.endsWith("/preview") ? check() : { ...version(), ...body },
  }));
});
afterEach(() => {
  sessionStorage.clear();
  setWebToken("");
  vi.useRealTimers();
});

describe("7c.1 source transfer", () => {
  it("shows Russian transfer and preflight actions on a merchant order", async () => {
    await setupLocale("ru");
    try {
      const w = await open(false);
      expect(w.get(tid("web")).text()).toBe("Доработать на холсте");
      expect(w.get(tid("upload")).text()).toBe("Импортировать MP4 с разрешением");
      await click(w, "web");
      await w.get(tid("job-list")).setValue(jobId);
      await flushPromises();
      expect(w.get(tid("inspect")).text()).toBe("Проверить без изменений");
    } finally {
      await setupLocale("zh");
    }
  });
  it("localizes system version titles in Russian without translating a merchant’s job title", async () => {
    await setupLocale("ru");
    try {
      const source = { ...localVersion(), title: "逐镜精修" };
      const web = { ...version(), title: "原片", project_id: "MCSECOND", version: 2 };
      get.mockResolvedValueOnce({ data: state([source, web]) });
      const w = await open(false);
      expect(w.text()).toContain("Монтаж по кадрам");
      expect(w.text()).not.toContain("逐镜精修");
      expect(w.text()).toContain("原片");
    } finally {
      await setupLocale("zh");
    }
  });

  it("translates combined shot and price-card issues without translating quoted copy", async () => {
    await setupLocale("ru");
    try {
      const detail = "成片文字与确认方案冲突，S1 正文标题「商品」，文案金额与工单售价不一致。价格卡标价「¥19」，适用条件与已确认简报不一致";
      const { message } = problem({ response: { data: { detail } } });
      expect(message).toContain("S1 Заголовок в ролике «商品»");
      expect(message).toContain("Цена на карточке «¥19»");
      expect(message.replace("商品", "")).not.toMatch(/[一-龥]/);
      expect(priceNotice("价格卡标价「¥19」请逐项核实金额、计价单位和适用条件"))
        .toContain("Цена на карточке «¥19» — проверьте сумму");
    } finally {
      await setupLocale("zh");
    }
  });

  it("requires an explicit order, signed-off brief, variant preview and attestation before confirming", async () => {
    const w = mount(EcomCanvas, { props: { scope, job }, global });
    await w.get("[data-testid=job-canvas]").trigger("click");
    await flushPromises();
    expect(w.find(tid("inspect")).exists()).toBe(false);
    await w.get(tid("order")).setValue("O1");
    await flushPromises();
    await click(w, "inspect");
    expect(post).toHaveBeenCalledTimes(1);
    expect(post.mock.calls[0][1]).toEqual({ ...scope, job_id: jobId, variant: "branded", brief_version: 3, expected_revision: 7 });
    expect(w.text()).toContain("¥0.00");
    expect(w.text()).toContain("缺失");
    expect(w.get(tid("confirm")).attributes("disabled")).toBeDefined();
    await w.get(tid("attest")).setValue(true);
    await click(w, "confirm");
    expect(post.mock.calls[1][1]).toEqual({ ...post.mock.calls[0][1], preview_hash: check().preview_hash, request_id: expect.any(String) });
    expect(push).toHaveBeenCalledWith({ name: "commercial-canvas", params: { id } });
  });
  it("filters out CLI tasks; identical sources reopen directly without a second import", async () => {
    const w = await open(false);
    await click(w, "web");
    expect(w.get(tid("job-list")).text()).not.toContain("unknown");
    await w.get(tid("job-list")).setValue(jobId);
    await flushPromises();
    get.mockResolvedValueOnce({ data: state([version()]) });
    post.mockResolvedValueOnce({ data: { ...check(), existing_project_id: id, existing_brief_version: 3 } });
    await click(w, "inspect");
    expect(w.text()).toContain("打开现有画布");
    expect(w.getComponent(RouterLinkStub).props("to")).toEqual({ name: "commercial-canvas", params: { id } });
    expect(w.find(tid("confirm")).exists()).toBe(false);
    expect(post).toHaveBeenCalledTimes(1);
  });
  it("compares changing durations and prices and requires an explicit new cut", async () => {
    get.mockResolvedValueOnce({ data: state([{ ...version(), duration_ms: 15000,
      card: { name: "尾卡", price: "19.90", note: "", cta: "", points: [] }, fingerprint: "b".repeat(64) }]) });
    post.mockResolvedValueOnce({ data: { ...check(), parent_version: 1, card: { name: "尾卡", price: "16.90", note: "", cta: "", points: [] } } });
    const w = await open();
    await click(w, "inspect");
    expect(w.get(tid("diff")).text()).toContain("19.90");
    expect(w.get(tid("diff")).text()).toContain("00:15.000");
    expect(w.get(tid("preview")).text()).toContain("16.90");
    expect(w.get(tid("preview")).text()).toContain("00:17.000");
    expect(w.get(tid("confirm")).text()).toContain("保留原稿");
    await w.get(tid("attest")).setValue(true);
    await w.get(tid("variant")).setValue("original");
    expect(w.find(tid("confirm")).exists()).toBe(false);
  });
  it("rejects a late preview, a mismatched order, and non-zero cost", async () => {
    const w = await open();
    const old = later<{data: ReturnType<typeof check>}>();
    post.mockImplementationOnce(() => old.promise);
    await click(w, "inspect");
    await w.get(tid("variant")).setValue("card");
    old.finish({ data: check() });
    await flushPromises();
    expect(w.find(tid("confirm")).exists()).toBe(false);
    await w.get(tid("variant")).setValue("branded");
    for (const fields of [{ order_id: "other" }, { incremental_cny: "0.01" }]) {
      post.mockResolvedValueOnce({ data: { ...check(), ...fields } });
      await click(w, "inspect");
      expect(w.find(tid("confirm")).exists()).toBe(false);
      expect(w.find("[role=alert]").exists()).toBe(true);
    }
  });
  it("a stale or unconfirmed brief blocks creation without hiding previous cuts", async () => {
    get.mockResolvedValueOnce({ data: { ...state([version()]), brief_status: "stale" } });
    const w = await open();
    expect(w.find(tid("inspect")).exists()).toBe(false);
    expect(w.text()).toContain("请先确认");
    expect(w.text()).toContain("打开画布");
  });
  it("checks effective production permission and pins the latest parent for a manual V2", async () => {
    get.mockResolvedValueOnce({ data: state([version()]) });
    const w = await open(false);
    await click(w, "upload");
    expect(w.get(tid("grant")).text()).not.toContain("已撤回");
    await w.get(tid("grant")).setValue("G1");
    const file = new File(["video"], "V2.mp4", { type: "video/mp4" });
    const input = w.get(tid("file"));
    Object.defineProperty(input.element, "files", { configurable: true, value: [new File([], "empty.mp4")] });
    await input.trigger("change");
    expect(w.get(tid("inspect")).attributes("disabled")).toBeDefined();
    Object.defineProperty(input.element, "files", { value: [file] });
    await input.trigger("change");
    post.mockResolvedValueOnce({ data: { ...check(), parent_version: 1, mode: "whole", variant: "upload", job_id: "", shots: [], fingerprint: "u" } });
    await click(w, "inspect");
    expect(w.text()).toContain("在 V1 上追加人工新版");
    expect(post.mock.calls[0][0]).toMatch(/media\/preview$/);
    expect(post.mock.calls[0][1]).toBe(file);
    expect(post.mock.calls[0][2].params).toEqual({ ...scope, grant_id: "G1", parent_version: 1, expected_revision: 7, brief_version: 3 });
    await w.get(tid("attest")).setValue(true);
    post.mockImplementationOnce(async (_url, _body, config) => ({ data: { ...version(), ...config.params } }));
    await click(w, "confirm");
    expect(post.mock.calls[1][1]).toBe(file);
    expect(post.mock.calls[1][2].params).toEqual({ ...post.mock.calls[0][2].params, preview_hash: check().preview_hash, request_id: expect.any(String) });
  });
  it("does not treat a missing receipt during a reload as a definite failure", async () => {
    const key = JSON.stringify(["commercial", scope.workspace_id, scope.actor_id, order.id]);
    sessionStorage.setItem(key, "pending-1234");
    const w = await open();
    const marker = { ...identity, request_id: "pending-1234" };
    get.mockResolvedValueOnce({ data: { ...marker, found: false } });
    await click(w, "verify");
    expect(w.text()).toContain("可能仍在处理");
    expect(sessionStorage.getItem(key)).toBe(marker.request_id);
    get.mockResolvedValueOnce({ data: { ...marker, found: true, project_id: version().project_id } });
    await click(w, "verify");
    expect(push).toHaveBeenCalledOnce();
    expect(sessionStorage.getItem(key)).toBeNull();
    expect(post).not.toHaveBeenCalled();
  });
  it("keeps the original request through 503 and remount, avoiding duplicate confirmation", async () => {
    const w = await open();
    await click(w, "inspect");
    await w.get(tid("attest")).setValue(true);
    post.mockRejectedValueOnce({ response: { status: 503 } });
    await click(w, "confirm");
    const sent = post.mock.calls[1][1];
    w.unmount();
    const next = await open();
    expect(next.find(tid("inspect")).exists()).toBe(false);
    await click(next, "retry");
    expect(post.mock.calls[2][1]).toEqual(sent);
    expect(push).toHaveBeenCalledTimes(1);
  });
  it("a lost response can be recovered by exact receipt even after leaving the source page", async () => {
    const w = await open();
    await click(w, "inspect");
    await w.get(tid("attest")).setValue(true);
    post.mockRejectedValueOnce(new Error("timeout"));
    await click(w, "confirm");
    const { request_id } = post.mock.calls[1][1];
    get.mockResolvedValueOnce({ data: { ...identity, request_id: "other", found: true, project_id: id } });
    await click(w, "verify");
    expect(push).not.toHaveBeenCalled();
    get.mockResolvedValueOnce({ data: { ...identity, request_id, found: true, project_id: id } });
    await click(w, "verify");
    expect(post).toHaveBeenCalledTimes(2);
    expect(push).toHaveBeenCalledOnce();
  });
  it("discards stale 409 previews and prevents a submit response from navigating a new page", async () => {
    const w = await open();
    await click(w, "inspect");
    await w.get(tid("attest")).setValue(true);
    post.mockRejectedValueOnce({ response: { status: 409, data: { detail: "来源变更" } } });
    await click(w, "confirm");
    expect(w.find(tid("confirm")).exists()).toBe(false);
    expect(w.text()).toContain("来源变更");
    await click(w, "inspect");
    await w.get(tid("attest")).setValue(true);
    const old = later<{ data: Version }>();
    post.mockReturnValueOnce(old.promise);
    await click(w, "confirm");
    w.unmount();
    old.finish({ data: { ...version(), request_id: post.mock.calls[3][1].request_id } });
    await flushPromises();
    expect(push).not.toHaveBeenCalled();
  });
});

describe("7c.1 immutable canvas", () => {
  const canvas = async () => {
    const w = mount(CommercialCanvasView, { props: { id }, global });
    await flushPromises();
    return w;
  };
  it("routes commercial IDs separately and gates disabled workspaces and shared sessions", async () => {
    expect(router.resolve("/projects/" + id + "/canvas").name).toBe("commercial-canvas");
    expect(router.resolve("/projects/ABC123456789ABCD/canvas").name).toBe("project-canvas");
    const auth = useAuthStore();
    const original = { ...auth.me! };
    auth.me = { ...original, ecom_canvas_enabled: false };
    const w = await canvas();
    expect(w.text()).toBe("");
    auth.me = { ...original, via_token: true };
    await flushPromises();
    expect(get).not.toHaveBeenCalled();
    auth.me = { ...original, merchant_enabled: false, merchant_readonly: true };
    await flushPromises();
    expect(get).not.toHaveBeenCalled();
  });
  it("uses only bearer-protected commercial media and preserves the order link and separate tracks", async () => {
    const w = await canvas();
    expect(w.get(tid("final")).attributes("src")).toMatch(/^blob:/);
    expect(w.get("img").attributes("src")).toMatch(/^blob:/);
    expect(w.find("audio").exists()).toBe(false);
    expect(w.findComponent(RouterLinkStub).props("to")).toEqual({ name: "merchant", query: { order: "O1" } });
    await click(w, "shot-S2");
    expect(w.text()).toContain("倒奶");
    expect(w.text()).toContain("第二镜");
    expect(w.find(tid("clip")).exists()).toBe(true);
    expect(w.find("audio").exists()).toBe(true);
    expect(w.get(tid("position")).text()).toBe("S2");
    expect(w.text()).not.toContain("开场");
    expect(revoke).toHaveBeenCalledTimes(1);
    for (const [path, config] of get.mock.calls) {
      expect(path).toMatch(/^\/api\/v1\/web\/commercial\/projects\/MC/);
      expect(path).not.toContain("session-for-test");
      expect(config.headers.Authorization).toBe("Bearer session-for-test");
    }
    w.unmount();
    expect(revoke).toHaveBeenCalledTimes(create.mock.calls.length);
    expect(post).not.toHaveBeenCalled();
  });
  it("seeks in final media time including estimated shots, freeze, transitions, price and silent brand tail", async () => {
    const w = await canvas();
    for (const [n, expected] of [[0,"估算"], [6200,"S2"], [9800,"定格"], [10000,"交叠"],
        [10400,"价格卡"], [12000,"价格卡"], [15000,"品牌片尾"], [17000,"品牌片尾"]] as const) {
      await w.get(tid("seek")).setValue(String(n));
      expect(w.get(tid("position")).text()).toContain(expected);
    }
    expect(locate(version().timeline, 3000, 17000).map(s => s.shot_id)).toEqual(["S2"]);
    expect(w.text()).toContain("不能用于精切或自动重拍");
    expect(post).not.toHaveBeenCalled();
  });
  it("keeps the source panel in sync with playback, including the price overlap and brand", async () => {
    const w = await canvas();
    const player = w.get<HTMLVideoElement>(tid("final"));
    for (const [time, label, id] of [[3.2, "S2", "S2"], [10.2, "价格卡交叠", "S2"], [11, "价格卡", ""],
        [15.5, "品牌片尾", ""], [0.1, "S1", "S1"]] as const) {
      player.element.currentTime = time;
      await player.trigger("timeupdate");
      expect(w.get(tid("position")).text()).toContain(label);
      if (id) expect(w.get(tid("shot-" + id)).attributes("aria-current")).toBe("true");
      else expect(w.get(tid("layer")).text()).toContain(label);
    }
    expect(post).not.toHaveBeenCalled();
  });
  it("keeps unverified whole videos as one standalone node", async () => {
    get.mockResolvedValueOnce({ data: { ...version(), variant: "upload", mode: "whole", job_id: "", shots: [],
      timeline: [{ kind: "unknown", start_ms: 0, end_ms: 17000 }] } });
    const w = await canvas();
    expect(w.text()).toContain("独立整片");
    expect(w.text()).toContain("来源未核实");
    expect(w.find(tid("shot-S1")).exists()).toBe(false);
    expect(w.find(tid("final")).exists()).toBe(true);
    expect(get).toHaveBeenCalledTimes(2);
  });
  it("aborts media and ignores delayed blobs on a workspace or operator switch", async () => {
    const old = later<{ data: Blob }>();
    get.mockResolvedValueOnce({ data: version() }).mockReturnValueOnce(old.promise);
    const w = await canvas();
    const signal = get.mock.calls[1][1].signal;
    const auth = useAuthStore();
    auth.me = { ...auth.me!, user_id: "new" };
    await flushPromises();
    expect(signal.aborted).toBe(true);
    expect(w.find(tid("final")).exists()).toBe(false);
    old.finish({ data: new Blob(["old"]) });
    await flushPromises();
    expect(create).toHaveBeenCalledTimes(1);
    expect(revoke).toHaveBeenCalledOnce();
    expect(w.text()).not.toContain("桂花拿铁");
  });
  it("revalidates active sessions without resetting playback and clears all players after permission revocation", async () => {
    vi.useFakeTimers();
    const w = await canvas();
    const original = w.get(tid("final")).element;
    await click(w, "shot-S2");
    await w.get(tid("seek")).setValue("6200");
    const count = create.mock.calls.length;
    await vi.advanceTimersByTimeAsync(60000);
    expect(w.get(tid("final")).element).toBe(original);
    expect(w.get(tid("position")).text()).toBe("S2");
    expect(create).toHaveBeenCalledTimes(count);
    get.mockRejectedValueOnce({ response: { status: 404 } });
    document.dispatchEvent(new Event("visibilitychange"));
    await flushPromises();
    expect(w.find(tid("final")).exists()).toBe(false);
    expect(w.find("audio").exists()).toBe(false);
    expect(revoke).toHaveBeenCalledTimes(count);
  });
  it("an earlier visibility check cannot resurrect a later denied canvas", async () => {
    const w = await canvas();
    const old = later<{data: Version}>();
    get.mockReturnValueOnce(old.promise).mockResolvedValueOnce({ data: { ...version(), available: false } });
    document.dispatchEvent(new Event("visibilitychange"));
    document.dispatchEvent(new Event("visibilitychange"));
    await flushPromises();
    old.finish({ data: version() });
    await flushPromises();
    expect(w.find(tid("final")).exists()).toBe(false);
    expect(w.find("[role=alert]").exists()).toBe(true);
  });
  it("does not fall back to a different clip when selected media is unavailable", async () => {
    get.mockResolvedValueOnce({ data: version() }).mockRejectedValueOnce({ response: { status: 409 } });
    const w = await canvas();
    expect(w.find(tid("final")).exists()).toBe(false);
    expect(w.text()).toContain("重新核实原件及许可");
    expect(get).toHaveBeenCalledTimes(4);
    expect(get.mock.calls.at(-1)?.[0]).toContain("/projects/" + id);
    expect(w.find("img").exists()).toBe(false);
    expect(w.find("a[download]").exists()).toBe(false);
  });
});

describe("7c.1 version evidence, recovery and source selection", () => {
  const v2 = { ...version(), job_id: "web-other", version: 2, parent_version: 1,
    project_id: "MC987654321ABCDE", title: "协作者新稿", fingerprint: "b".repeat(64) };
  const preview = { ...check(), parent_version: 2, fingerprint: "c".repeat(64) };
  const key = JSON.stringify(["commercial", scope.workspace_id, scope.actor_id, order.id]);

  it("refreshes the actual parent, separates a same-job comparison and requires a fresh attestation", async () => {
    get.mockResolvedValueOnce({ data: state([version()]) });
    const w = await open();
    post.mockResolvedValueOnce({ data: { ...preview, parent_version: 1 } });
    await click(w, "inspect");
    await w.get(tid("attest")).setValue(true);
    const wait = later<{ data: ReturnType<typeof state> }>();
    get.mockReturnValueOnce(wait.promise);
    post.mockResolvedValueOnce({ data: preview });
    await click(w, "inspect");
    expect(w.get(tid("diff")).text()).toContain("父版本 V2");
    expect(w.get(tid("attest")).attributes("disabled")).toBeDefined();
    await click(w, "confirm");
    expect(post).toHaveBeenCalledTimes(2);
    wait.finish({ data: state([version(), v2]) });
    await flushPromises();
    expect(w.get(tid("diff")).text()).toContain(v2.title);
    expect(w.get(tid("prior")).text()).toContain("仅供对照 V1");
    expect(w.get(tid("confirm")).attributes("disabled")).toBeDefined();
    await w.get(tid("attest")).setValue(true);
    post.mockRejectedValueOnce({ response: { status: 503 } });
    await click(w, "confirm");
    expect(w.get(tid("pending-source")).text()).toContain("父版本 V2");
    const { request_id } = post.mock.calls[2][1];
    get.mockResolvedValueOnce({ data: { ...identity, request_id, found: true, project_id: id } });
    await click(w, "verify");
    expect(push).toHaveBeenCalledOnce();
    expect(post).toHaveBeenCalledTimes(3);
  });

  it.each(["absent", "ahead", "foreign", "timeout"])("blocks a parent refresh that is %s", async mode => {
    const w = await open();
    post.mockResolvedValueOnce({ data: preview });
    if (mode === "timeout") get.mockRejectedValueOnce(new Error("timeout"));
    else get.mockResolvedValueOnce({ data: state(mode === "absent" ? [] : [mode === "ahead"
      ? { ...v2, version: 3 } : { ...v2, actor_id: "other" }]) });
    await click(w, "inspect");
    expect(w.get(tid("confirm")).attributes("disabled")).toBeDefined();
    expect(w.get(tid("preview")).text()).toContain("重新预检");
    await click(w, "confirm");
    expect(post).toHaveBeenCalledOnce();
  });

  it("keeps an earlier binding historical and never labels it a current matching approval", async () => {
    const prev = { ...version(), brief_version: 1 };
    get.mockResolvedValueOnce({ data: state([prev]) });
    const w = await open();
    post.mockResolvedValueOnce({ data: { ...check(), existing_brief_version: 1, existing_project_id: id } });
    await click(w, "inspect");
    expect(w.get(tid("preview")).text()).toContain("当前简报 V3");
    expect(w.get(tid("binding")).text()).toContain("所属简报 V1");
    expect(w.text()).toContain("仅可查看历史稿");
    expect(w.text()).not.toContain("打开现有画布");
    expect(w.find(tid("confirm")).exists()).toBe(false);
    expect(w.find(tid("attest")).exists()).toBe(false);
  });

  it("hides damaged media and supports a separate explicit grant without renewing old access", async () => {
    const list = { data: state([{ ...version(), available: false, title: "原稿私有名称" }]) };
    get.mockResolvedValueOnce(list).mockResolvedValueOnce(list);
    const w = await open();
    post.mockResolvedValueOnce({ data: { ...check(), existing_brief_version: 3, existing_project_id: id } });
    await click(w, "inspect");
    expect(w.findComponent(RouterLinkStub).exists()).toBe(false);
    expect(w.text()).not.toContain("原稿私有名称");
    post.mockResolvedValueOnce({ data: { ...preview, parent_version: 1, reauthorization_of: 1 } });
    await click(w, "inspect");
    expect(w.get(tid("preview")).text()).toContain("原稿 V1 的授权状态保持不变");
    expect(w.get(tid("confirm")).attributes("disabled")).toBeDefined();
    await w.get(tid("attest")).setValue(true);
    expect(w.get(tid("confirm")).attributes("disabled")).toBeUndefined();
    expect(w.findComponent(RouterLinkStub).exists()).toBe(false);
  });

  it.each([404, 409])("parks a lost receipt after %i and rechecks only its ID after a remount", async status => {
    const request_id = "pending-unavailable";
    sessionStorage.setItem(key, request_id);
    const w = await open(false);
    get.mockRejectedValueOnce({ response: { status, data: { detail: "请核对凭据或文件" } } });
    await click(w, "verify");
    expect(w.text()).toContain("请核对凭据或文件");
    expect(w.find(tid("retry")).exists()).toBe(false);
    await click(w, "dismiss");
    expect(w.find(tid("upload")).exists()).toBe(true);
    expect(w.get(tid("recall")).text()).toContain(request_id);
    expect(push).not.toHaveBeenCalled();
    w.unmount();
    const next = await open();
    expect(next.find(tid("inspect")).exists()).toBe(true);
    get.mockResolvedValueOnce({ data: { ...identity, request_id, project_id: id, found: true } });
    await click(next, "recall");
    expect(get.mock.calls.at(-1)?.[0]).toContain("/canvas/requests/" + request_id);
    expect(post).not.toHaveBeenCalled();
    expect(push).toHaveBeenCalledOnce();
    expect(next.find(tid("recall")).exists()).toBe(false);
  });

  const upload = async () => {
    get.mockResolvedValueOnce({ data: state([version()]) });
    const w = await open(false);
    await click(w, "upload");
    await w.get(tid("grant")).setValue("G1");
    const file = new File(["video"], "门店新片 V2.mp4", { type: "video/mp4" });
    const input = w.get(tid("file"));
    Object.defineProperty(input.element, "files", { configurable: true, value: [file] });
    await input.trigger("change");
    post.mockResolvedValueOnce({ data: { ...preview, parent_version: 1, mode: "whole",
      variant: "upload", job_id: "", shots: [] } });
    await click(w, "inspect");
    await w.get(tid("attest")).setValue(true);
    post.mockRejectedValueOnce({ response: { status: 503 } });
    await click(w, "confirm");
    return { w, file };
  };
  it("labels the precise MP4, grant, order and parent when retrying from the web job page", async () => {
    const { w, file } = await upload();
    w.unmount();
    get.mockResolvedValueOnce({ data: state([version()]) });
    const next = await open();
    expect(next.text()).toContain("工单 O1");
    const description = next.get(tid("pending-source")).text();
    for (const expected of [file.name, "制作授权 G1", "父版本 V1", "简报 V3"]) expect(description).toContain(expected);
    const params = post.mock.calls[1][2].params;
    get.mockResolvedValueOnce({ data: order }).mockResolvedValueOnce({ data: state([version()]) });
    post.mockResolvedValueOnce({ data: { ...version(), ...params } });
    await click(next, "retry");
    expect(post.mock.calls[2][1]).toBe(file);
    expect(post.mock.calls[2][2].params).toEqual(params);
    expect(push).toHaveBeenCalledOnce();
  });
  it.each(["new parent", "replaced grant", "new brief"])("allows receipt lookup but no replay after %s", async change => {
    const { w } = await upload();
    w.unmount();
    const stale = change === "replaced grant" ? { ...order, grants: [] } : order;
    get.mockResolvedValueOnce({ data: {
      ...state(change === "new parent" ? [v2, version()] : [version()]),
      brief_version: change === "new brief" ? 4 : 3,
    } });
    const next = mount(CanvasTransfer, { props: { order: stale }, global });
    await flushPromises();
    expect(next.find(tid("retry")).exists()).toBe(false);
    expect(next.text()).toContain("请先核对结果");
    const { request_id } = post.mock.calls[1][2].params;
    get.mockResolvedValueOnce({ data: { ...identity, request_id, project_id: id, found: true } });
    await click(next, "verify");
    expect(push).toHaveBeenCalledOnce();
    expect(post).toHaveBeenCalledTimes(2);
  });
  it("a hard rejection after an ambiguous send clears the hidden File and the attestation", async () => {
    const { w } = await upload();
    get.mockResolvedValueOnce({ data: order }).mockResolvedValueOnce({ data: state([version()]) });
    post.mockRejectedValueOnce({ response: { status: 409, data: { detail: "工单已更新" } } });
    await click(w, "retry");
    expect(w.text()).toContain("工单已更新");
    expect(w.get<HTMLInputElement>(tid("file")).element.files?.length).toBeFalsy();
    expect(w.get(tid("inspect")).attributes("disabled")).toBeDefined();
    expect(w.find(tid("confirm")).exists()).toBe(false);
    await click(w, "inspect");
    expect(post).toHaveBeenCalledTimes(3);
  });
  it("a denied verification of a pending file no longer permits retransmission", async () => {
    const { w } = await upload();
    get.mockRejectedValueOnce({ response: { status: 404 } });
    await click(w, "verify");
    expect(w.find(tid("retry")).exists()).toBe(false);
    await click(w, "dismiss");
    expect(w.get(tid("inspect")).attributes("disabled")).toBeDefined();
    expect(post).toHaveBeenCalledTimes(2);
  });

  it.each(["new parent", "parent changed", "revoked", "new brief", "foreign", "unreadable"])(
    "discards the original MP4 when the server changes after an inconclusive receipt (%s)", async change => {
      const { w, file } = await upload();
      const { request_id } = post.mock.calls[1][2].params;
      get.mockResolvedValueOnce({ data: { ...identity, request_id, found: false, project_id: null } })
        .mockResolvedValueOnce({ data: order }).mockResolvedValueOnce({ data: state([version()]) });
      await click(w, "verify");
      expect(w.text()).toContain(file.name);
      expect(w.find(tid("retry")).exists()).toBe(true);
      if (change === "unreadable") get.mockRejectedValueOnce(new Error("order offline"));
      else get.mockResolvedValueOnce({ data: change === "foreign" ? { ...order, actor_id: "other" }
        : change === "revoked" ? { ...order, grants: [] } : order });
      const list = change === "new parent" ? [version(), v2] :
        [change === "parent changed" ? { ...version(), fingerprint: v2.fingerprint } : version()];
      get.mockResolvedValueOnce({ data: { ...state(list), brief_version: change === "new brief" ? 4 : 3 } });
      await click(w, "retry");
      expect(get.mock.calls.slice(-2).map(([url]) => url)).toEqual([
        expect.stringMatching(/orders\/O1$/), expect.stringMatching(/orders\/O1\/versions$/),
      ]);
      expect(post).toHaveBeenCalledTimes(2);
      expect(w.text()).not.toContain(file.name);
      expect(w.text()).toContain(request_id);
      expect(w.find(tid("retry")).exists()).toBe(false);
      expect(w.find(tid("verify")).exists()).toBe(true);
      await click(w, "dismiss");
      expect(w.get(tid("recall")).text()).toContain(request_id);
    });

  it("keeps only the original ID after retry authentication expires, scoped to actor, shop and order", async () => {
    const { w, file } = await upload();
    const { request_id } = post.mock.calls[1][2].params;
    get.mockResolvedValueOnce({ data: order }).mockResolvedValueOnce({ data: state([version()]) });
    post.mockRejectedValueOnce({ response: { status: 401 } });
    await click(w, "retry");
    expect(post.mock.calls[2][1]).toBe(file);
    expect(post.mock.calls[2][2].params.request_id).toBe(request_id);
    w.unmount();
    for (const other of [{ actor_id: "other" }, { workspace_id: "other" }, { id: "O2" }]) {
      const page = mount(CanvasTransfer, { props: { order: { ...order, ...other } }, global });
      await flushPromises();
      expect(page.text()).not.toContain(request_id);
      expect(page.text()).not.toContain(file.name);
      page.unmount();
    }
    const resumed = await open(false);
    expect(resumed.get(tid("recall")).text()).toContain(request_id);
    expect(resumed.find(tid("retry")).exists()).toBe(false);
    get.mockResolvedValueOnce({ data: { ...identity, request_id, found: true, project_id: id } });
    await click(resumed, "recall");
    expect(push).toHaveBeenCalledOnce();
    expect(post).toHaveBeenCalledTimes(3);
    expect(resumed.text()).not.toContain(request_id);
  });

  it("does not resend when leaving the order during the retry checks", async () => {
    const { w } = await upload();
    const pending = later<{ data: Order }>();
    get.mockReturnValueOnce(pending.promise).mockResolvedValueOnce({ data: state([version()]) });
    await click(w, "retry");
    await click(w, "retry");
    w.unmount();
    pending.finish({ data: order });
    await flushPromises();
    expect(post).toHaveBeenCalledTimes(2);
    const next = await open();
    expect(next.text()).toContain(post.mock.calls[1][2].params.request_id);
    await click(next, "dismiss");
  });

  it("finds a Web job beyond the first 50, rejects wrong IDs/status, and drops late lookups", async () => {
    const w = await open(false);
    get.mockResolvedValueOnce({ data: { jobs: Array(50).fill({ ...job, status: "failed" }) } });
    await click(w, "web");
    const field = w.get(tid("job-number"));
    const count = get.mock.calls.length;
    await field.setValue("web-" + "x".repeat(77));
    await click(w, "lookup");
    expect(get).toHaveBeenCalledTimes(count);
    await field.setValue(jobId);
    for (const bad of [{ job_id: "web-other" }, { source: "cli" }, { status: "running" }]) {
      get.mockResolvedValueOnce({ data: { ...job, ...bad } });
      await click(w, "lookup");
      expect(w.find(tid("inspect")).exists()).toBe(false);
    }
    const wait = later<{data: EcomJobDetail}>();
    get.mockReturnValueOnce(wait.promise);
    await click(w, "lookup");
    await field.setValue("web-different");
    wait.finish({ data: job });
    await flushPromises();
    expect(w.find(tid("inspect")).exists()).toBe(false);
    await field.setValue(jobId);
    await click(w, "lookup");
    await click(w, "inspect");
    expect(post.mock.calls[0][1].job_id).toBe(jobId);
    await field.setValue("web-different");
    expect(w.find(tid("confirm")).exists()).toBe(false);
  });

  it("shows rendered copy and tracking separately from script, old voice and unknown clips", async () => {
    const v = version();
    v.voice = "历史全局音色";
    v.speed = 9;
    v.body_offer = { price: "19.90", cta: "欢迎到店", note: "店内价", status: "verified" };
    Object.assign(v.shots[0], {
      onscreen_status: "verified", onscreen_text: "实际标题\n店内价 19.90", script_onscreen_text: "计划标题",
      source_status: { audio: "missing", overlay: "verified", clip: "mismatch" },
      voice: "合成音色", speed: 1.12, style: "轻松", voice_source: "synthesized",
    });
    get.mockResolvedValueOnce({ data: v });
    const w = mount(CommercialCanvasView, { props: { id }, global });
    await flushPromises();
    expect(w.get(tid("rendered")).text()).toContain("实际标题\n店内价 19.90");
    expect(w.get(tid("script-text")).text()).toContain("计划标题");
    expect(w.get(tid("source-status")).text()).toContain("原镜 · 与合成记录不符");
    expect(w.get(tid("voice")).text()).toContain("合成音色 / 1.12 / 轻松");
    expect(w.text()).toContain("欢迎到店");
    await click(w, "shot-S2");
    expect(w.get(tid("rendered")).text()).toContain("未核实");
    expect(w.get(tid("script-text")).text()).toContain("第二镜");
    expect(w.get(tid("voice")).text()).toContain("配音来源未核实");
    expect(w.text()).not.toContain("历史全局音色");
  });

  it("requires a new protected GET to download and rejects revoked access without a cached link", async () => {
    const w = mount(CommercialCanvasView, { props: { id }, global });
    await flushPromises();
    const blob = w.get(tid("final")).attributes("src");
    const link = w.get("a[download]");
    expect(link.attributes("href")).toBeUndefined();
    const count = get.mock.calls.length;
    get.mockRejectedValueOnce({ response: { status: 404 } });
    await link.trigger("click");
    await flushPromises();
    expect(get.mock.calls.length).toBe(count + 1);
    expect(get.mock.calls.at(-1)?.[0]).toContain("/media/F");
    expect(revoke).toHaveBeenCalledWith(blob);
    expect(w.find("a[download]").exists()).toBe(false);
    expect(w.find(tid("final")).exists()).toBe(false);
  });
  it("drops a late download after a workspace switch", async () => {
    const w = mount(CommercialCanvasView, { props: { id }, global });
    await flushPromises();
    const pending = later<{data: Blob}>();
    get.mockReturnValueOnce(pending.promise);
    const calls = create.mock.calls.length;
    await w.get("a[download]").trigger("click");
    const signal = get.mock.calls.at(-1)?.[1].signal;
    const auth = useAuthStore();
    auth.me = { ...auth.me!, user_id: "other" };
    await flushPromises();
    expect(signal.aborted).toBe(true);
    pending.finish({ data: new Blob(["unavailable"]) });
    await flushPromises();
    expect(create.mock.calls.length).toBe(calls);
  });
});

describe("7c.1 cross-view receipts and evidence", () => {
  const key = JSON.stringify(["commercial", scope.workspace_id, scope.actor_id, order.id]);
  const delayedSend = async () => {
    const w = await open();
    await click(w, "inspect");
    await w.get(tid("attest")).setValue(true);
    const response = later<{ data: Version }>();
    post.mockReturnValueOnce(response.promise);
    await click(w, "confirm");
    w.unmount();
    return { request_id: post.mock.calls[1][1].request_id, response };
  };
  it("merges a late 409 with earlier receipts, without losing any IDs after another success", async () => {
    sessionStorage.setItem(key + ":receipts", "older");
    let reject!: (error: unknown) => void;
    const first = await open();
    await click(first, "inspect");
    await first.get(tid("attest")).setValue(true);
    post.mockReturnValueOnce(new Promise((_, fail) => { reject = fail; }));
    await click(first, "confirm");
    const id1 = post.mock.calls[1][1].request_id;
    first.unmount();
    const next = await open();
    expect(next.text()).toContain(id1);
    reject({ response: { status: 409 } });
    await flushPromises();
    expect(next.findAll(tid("recall"))).toHaveLength(2);
    expect(next.text()).toContain(id1);
    await click(next, "inspect");
    await next.get(tid("attest")).setValue(true);
    await click(next, "confirm");
    expect(post.mock.calls[3][1].request_id).not.toBe(id1);
    expect(sessionStorage.getItem(key + ":receipts")).toBe(id1 + ",older");
    next.unmount();
    const final = await open(false);
    get.mockResolvedValueOnce({ data: { ...identity, request_id: id1, found: true, project_id: id } });
    await click(final, "recall");
    expect(sessionStorage.getItem(key + ":receipts")).toBe("older");
    expect(final.get(tid("recall")).text()).toContain("older");
  });
  it("refreshes the currently mounted order on late 201 and leaves navigation alone", async () => {
    const { request_id, response } = await delayedSend();
    const current = await open(false);
    expect(current.text()).toContain(request_id);
    get.mockResolvedValueOnce({ data: state([version()]) });
    response.finish({ data: { ...version(), request_id } });
    await flushPromises();
    expect(current.text()).toContain("V1");
    expect(current.text()).not.toContain(request_id);
    expect(push).not.toHaveBeenCalled();
    expect(get.mock.calls.filter(([url]) => url.endsWith("/versions"))).toHaveLength(3);
  });
  it("shows each source line and makes all uncertain prices, title and voice discrepancies reviewable", async () => {
    const w = await open();
    const warning = "请核对周末的限制";
    const data = { ...check(), order_title: "桂花拿铁", catalog_title: "桂花拿铁", brief_title: "桂花拿铁",
      production_title: "桂花拿铁特调", warnings: [warning, "商品名称有差异", "纯画面简报有配音"],
      price_evidence: [
        { shot_id: "S1", origin: "正文标题", status: "verified", comparison: "matched", text: "首杯19.9元", amounts: ["19.9"] },
        { shot_id: "S2", origin: "口播", status: "verified", comparison: "review", text: "周末19块9", amounts: ["19.9"], warning },
        { shot_id: "", origin: "价格卡标价", status: "derived", comparison: "review", text: "店内价19.90", amounts: ["19.90"] },
      ] };
    post.mockResolvedValueOnce({ data });
    await click(w, "inspect");
    expect(w.get(tid("titles")).text()).toContain("实际制作标题 · 桂花拿铁特调");
    const text = w.get(tid("price-evidence")).text();
    for (const part of ["S1 · 正文标题", "首杯19.9元", "S2 · 口播", "周末19块9", "价格卡标价", "店内价19.90"]) {
      expect(text).toContain(part);
    }
    expect(text.match(/与工单一致/g)).toHaveLength(1);
    expect(w.text().match(/请核对周末的限制/g)).toHaveLength(1);
    const reviews = w.findAll(tid("review"));
    expect(reviews).toHaveLength(4);
    for (const box of reviews) {
      expect(w.get(tid("attest")).attributes("disabled")).toBeDefined();
      await box.setValue(true);
    }
    await w.get(tid("attest")).setValue(true);
    expect(w.get(tid("confirm")).attributes("disabled")).toBeUndefined();
    await reviews[0].setValue(false);
    expect(w.get(tid("confirm")).attributes("disabled")).toBeDefined();
    await reviews[0].setValue(true);
    expect(w.get(tid("confirm")).attributes("disabled")).toBeDefined();
    post.mockResolvedValueOnce({ data });
    await click(w, "inspect");
    expect(w.findAll<HTMLInputElement>(tid("review")).every(box => !box.element.checked)).toBe(true);
    expect(w.get(tid("attest")).attributes("disabled")).toBeDefined();
  });
  it("shows all historical recorded amounts without inferring agreement, then blocks the conflicting 422", async () => {
    const w = await open();
    const lines = ["团购价39.9", "仅工作日外卖可用 19.90"];
    post.mockResolvedValueOnce({ data: { ...check(), body_lines: [...lines, "原价45元"],
      shots: version().shots.map((shot, i) => ({ ...shot, onscreen_text: lines[i], onscreen_status: "verified" })),
      body_offer: { price: "19.90", note: "仅工作日外卖可用", status: "verified" } } });
    await click(w, "inspect");
    const rows = w.findAll(tid("historical-line")).map(row => row.text());
    expect(rows).toHaveLength(3);
    expect(rows[0]).toMatch(/S1.*有绘制记录.*团购价39.9/);
    expect(rows[1]).toMatch(/S2.*仅工作日外卖可用 19.90/);
    expect(rows[2]).toContain("原价45元");
    expect(w.text()).not.toContain("正文价格与引导 · 已核实");
    expect(w.text()).not.toContain("与工单一致");
    const detail = "S1 正文标题「团购价39.9」金额不符。S2 正文标价「仅工作日外卖可用 19.90」条件不符";
    post.mockRejectedValueOnce({ response: { status: 422, data: { detail } } });
    await click(w, "inspect");
    expect(w.get("[role=alert]").text()).toContain(detail);
    expect(w.find(tid("confirm")).exists()).toBe(false);
  });
  it("drops an outstanding download and revokes all players on a registered side-track 409", async () => {
    const w = mount(CommercialCanvasView, { props: { id }, global });
    await flushPromises();
    const pending = later<{ data: Blob }>();
    get.mockReturnValueOnce(pending.promise);
    await w.get("a[download]").trigger("click");
    const signal = get.mock.calls.at(-1)?.[1].signal;
    get.mockImplementation(async (url: string) => {
      if (url.endsWith("/media/S2A")) throw { response: { status: 409 } };
      if (url.includes("/media/")) return { data: new Blob(["still present"]) };
      return { data: { ...version(), available: false, bundle_status: "damaged", assets: {} } };
    });
    await click(w, "shot-S2");
    expect(w.text()).toContain("独立副本缺失或损坏");
    expect(signal.aborted).toBe(true);
    expect(w.find("a[download],video,audio,img").exists()).toBe(false);
    expect(revoke).toHaveBeenCalledTimes(create.mock.calls.length);
    const urls = create.mock.calls.length;
    pending.finish({ data: new Blob(["too late"]) });
    await flushPromises();
    expect(create).toHaveBeenCalledTimes(urls);
  });
  it("keeps an authenticated download available after local playback alone fails", async () => {
    const w = mount(CommercialCanvasView, { props: { id }, global });
    await flushPromises();
    await w.get(tid("final")).trigger("error");
    expect(w.text()).toContain("此浏览器无法播放");
    const link = w.get("a[download]");
    expect(link.attributes("href")).toBeUndefined();
    const save = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    try {
      await link.trigger("click");
      await flushPromises();
      expect(get.mock.calls.filter(([url]) => url.endsWith("/media/F"))).toHaveLength(2);
      expect(save).toHaveBeenCalledOnce();
    } finally { save.mockRestore(); }
  });
  it("separates verified references from a backup, a regenerated frame and script-only narration", async () => {
    const v = version();
    Object.assign(v.shots[0], { frame: null, clip_method: "references", frame_role: "backup",
      reference_images: ["ref.0"], narration: null, script_narration: "草稿念白" });
    Object.assign(v.shots[1], { frame_role: "regenerated", clip_method: "image_to_video" });
    v.assets["ref.0"] = asset("real-input");
    get.mockResolvedValueOnce({ data: v });
    const w = mount(CommercialCanvasView, { props: { id }, global });
    await flushPromises();
    expect(w.text()).toContain("备用图，未用作首帧");
    expect(w.text()).toContain("仅脚本文字，未核实口播 · 草稿念白");
    expect(w.get("img").attributes("alt")).toContain("实际参考图");
    expect(get.mock.calls.some(([url]) => url.endsWith("/media/real-input"))).toBe(true);
    await click(w, "shot-S2");
    expect(w.text()).toContain("补生图，未用于原镜");
    expect(w.text()).not.toContain("已采用首帧");
    expect(w.find("img").exists()).toBe(false);
  });
  it("only identifies an adopted first frame when the shot has a verified frame", async () => {
    const v = version();
    Object.assign(v.shots[0], { clip_method: "image_to_video", frame_role: "first_frame",
      source_status: { frame: "verified" } });
    get.mockResolvedValueOnce({ data: v });
    const w = mount(CommercialCanvasView, { props: { id }, global });
    await flushPromises();
    expect(w.get("img").attributes("alt")).toBe("首帧");
    expect(w.get(tid("source-status")).text()).toContain("已采用首帧");
    await click(w, "shot-S2");
    expect(w.get(tid("source-status")).text()).toContain("图片用途未核实");
  });
});

describe("temporary media failures", () => {
  it("rechecks the bundle before reloading the failed preview, then saves only after another click", async () => {
    const w = mount(CommercialCanvasView, { props: { id }, global });
    await flushPromises();
    const old = w.get(tid("final")).attributes("src");
    const side = w.get("img").attributes("src");
    const save = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    try {
      get.mockRejectedValueOnce({ response: { status: 503 } });
      await w.get("a[download]").trigger("click");
      await flushPromises();
      expect(revoke).toHaveBeenCalledWith(old);
      expect(w.find("a[download]").exists()).toBe(false);
      const before = get.mock.calls.length;
      const delayed = later<{ data: Version }>();
      get.mockReturnValueOnce(delayed.promise);
      await click(w, "retry-media");
      expect(w.get(tid("retry-media")).attributes("disabled")).toBeDefined();
      expect(get.mock.calls.length).toBe(before + 1);
      expect(get.mock.calls.at(-1)![0]).toMatch(/projects\/MC123456789ABCDE$/);
      delayed.finish({ data: version() });
      await flushPromises();
      expect(get.mock.calls.length).toBe(before + 2);
      expect(get.mock.calls.at(-1)![0]).toMatch(/media\/F$/);
      expect(w.get(tid("final")).attributes("src")).not.toBe(old);
      expect(w.get("img").attributes("src")).toBe(side);
      expect(save).not.toHaveBeenCalled();
      await w.get("a[download]").trigger("click");
      await flushPromises();
      expect(get.mock.calls.length).toBe(before + 3);
      expect(save).toHaveBeenCalledOnce();
    } finally { save.mockRestore(); }
  });

  it.each(["changed", "missing", "revoked", "different actor"])(
    "does not retry a dropped preview when revalidation fails (%s)", async reason => {
      get.mockResolvedValueOnce({ data: version() }).mockRejectedValueOnce(new Error("network"));
      const w = mount(CommercialCanvasView, { props: { id }, global });
      await flushPromises();
      const before = get.mock.calls.length;
      if (reason === "revoked") get.mockRejectedValueOnce({ response: { status: 404 } });
      else get.mockResolvedValueOnce({ data: { ...version(), ...(
        reason === "changed" ? { fingerprint: "c".repeat(64) } :
        reason === "missing" ? { available: false, bundle_status: "damaged" } : { actor_id: "other" }
      ) } });
      await click(w, "retry-media");
      expect(get.mock.calls.length).toBe(before + 1);
      expect(w.find("a[download],video,img").exists()).toBe(false);
      expect(w.get("[role=alert]").text()).toContain("重试");
    });

  it("ignores revalidation completing after a user switch", async () => {
    get.mockResolvedValueOnce({ data: version() }).mockRejectedValueOnce({ response: { status: 503 } });
    const w = mount(CommercialCanvasView, { props: { id }, global });
    await flushPromises();
    const pending = later<{ data: Version }>();
    get.mockReturnValueOnce(pending.promise);
    await click(w, "retry-media");
    const auth = useAuthStore();
    auth.me = null;
    await flushPromises();
    const before = get.mock.calls.length;
    pending.finish({ data: version() });
    await flushPromises();
    expect(get.mock.calls.length).toBe(before);
    expect(w.find("a[download],video,img").exists()).toBe(false);
  });
});

describe("7c.2 local refinement", () => {
  it("seeks at fractional cuts, isolates changes and submits only the selected recipe", async () => {
    const source: Version = {
      ...version(), mode: "whole", job_id: "", variant: "upload", shots: [], timeline: [], duration_ms: 1000,
      editor: {
        fps: 30, original: "LOCAL", editable: true, revision: 7, latest: 1, master_version: 1, master_id: id,
        master_asset: "F", link_hash: "a".repeat(64), adjustments: {},
        shots: [0, 11].map((start, i) => ({
          shot_id: "S" + (i + 1), start_frame: start, end_frame: i ? 30 : 11,
          scene_summary: "scene" + i, script_narration: "line" + i, model: null, source_id: null,
        })),
      },
    };
    const pause = vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => undefined);
    const load = vi.spyOn(HTMLMediaElement.prototype, "load").mockImplementation(() => undefined);
    const context = vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
    try {
      get.mockResolvedValueOnce({ data: source });
      post.mockImplementationOnce(async (_url, body) => ({
        data: { ...source, request_id: body.request_id, project_id: "MCSECOND", parent_version: 1, version: 2 },
      }));
      const w = mount(CommercialCanvasView, { props: { id }, global });
      await flushPromises();
      await w.get(tid("final")).trigger("loadedmetadata");
      await click(w, "shot-S2");
      expect((w.get(tid("final")).element as HTMLVideoElement).currentTime).toBeCloseTo(11 / 30, 2);
      const zoom = w.get<HTMLInputElement>('[data-testid="tune-zoom"]');
      await zoom.setValue("115");
      await click(w, "shot-S1");
      expect(zoom.element.value).toBe("100");
      await click(w, "shot-S2");
      expect(zoom.element.value).toBe("115");
      await w.get('[data-testid="save-edit"]').trigger("click");
      await flushPromises();
      expect(post.mock.calls[0][0]).toBe("/api/v1/web/commercial/orders/O1/projects/" + id + "/refine");
      expect(post.mock.calls[0][1]).toMatchObject({ ...scope, expected_revision: 7, parent_version: 1 });
      expect(Object.keys(post.mock.calls[0][1].adjustments)).toEqual(["S2"]);
      expect(push).toHaveBeenCalledWith({ name: "commercial-canvas", params: { id: "MCSECOND" } });
      w.unmount();
    } finally {
      pause.mockRestore();
      load.mockRestore();
      context.mockRestore();
    }
  });
});

function localVersion(): Version {
  return {
    ...version(), mode: "whole", variant: "upload", shots: [], timeline: [], job_id: "",
    editor: {
      fps: 30, master_version: 1, master_id: id, master_asset: "F", original: "LOCAL",
      latest: 1, editable: true, revision: 7, link_hash: "f".repeat(64), adjustments: {},
      shots: [0, 30].map((start, i) => ({
        shot_id: "S" + (i + 1), start_frame: start, end_frame: start + 30,
        scene_summary: "script", script_narration: "original", source_id: null, model: null,
      })),
      cues: {
        S1: [{ id: "C1", text: "Original", start_frame: 0, end_frame: 30, crossing: true }],
        S2: [{ id: "C1", text: "Original", start_frame: 30, end_frame: 60, crossing: true }],
      },
    },
  };
}

it("localizes shot motion, fallback and timing without changing the narration", async () => {
  await setupLocale("ru");
  try {
    const source = version();
    Object.assign(source.shots[0], { type: "hero", camera: "push_in", fallback: "inconsistent+ken_burns", trim_ms: 120 });
    get.mockResolvedValueOnce({ data: source });
    const w = mount(CommercialCanvasView, { props: { id }, global });
    await flushPromises();
    expect(w.text()).toContain("Главное фото товара");
    expect(w.text()).toContain("Плавное приближение");
    expect(w.text()).toContain("Изображения не совпадают + Движение по фотографии");
    expect(w.text()).toContain("120 мс");
    expect(w.text()).toContain("开场");
  } finally {
    await setupLocale("zh");
  }
});

it("uses Russian editing controls, durations and audio levels", async () => {
  await setupLocale("ru");
  const source = localVersion();
  source.editor!.pictures_hash = "a".repeat(64);
  source.editor!.shots[0].scene_summary = "Специи（1 秒）";
  source.editor!.shots[0].transition = { effect: "fade", frames: 6 };
  const ctx = vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
  try {
    get.mockResolvedValueOnce({ data: source });
    const w = mount(CommercialCanvasView, { props: { id }, global });
    await flushPromises();
    expect(w.get(tid("shot-S1")).attributes("title")).toBe("Специи (1 с)");
    expect(w.get('[data-testid="shorten"]').text()).toBe("−1 кадр");
    expect(w.get('[data-testid="transition-summary"]').text()).toContain("0.2 с · 6 кадров");
    expect(w.text()).toContain("30 кадр/с");
    await w.get('[data-testid="dialogue-tab"]').trigger("click");
    expect(w.text()).toContain("0 дБ");
    expect(w.text()).not.toMatch(/\(s\)|[0-9]f|\bfps\b|\bdB\b/);
  } finally {
    ctx.mockRestore();
    await setupLocale("zh");
  }
});

it("7c.3 edits one side of a crossing caption and only that shot's voice", async () => {
  const source = localVersion();
  const pause = vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => undefined);
  const load = vi.spyOn(HTMLMediaElement.prototype, "load").mockImplementation(() => undefined);
  const ctx = vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
  try {
    get.mockResolvedValueOnce({ data: source });
    post.mockImplementationOnce(async (_url, body) => ({
      data: { ...source, request_id: body.request_id, project_id: "MCSECOND", parent_version: 1, version: 2 },
    }));
    const w = mount(CommercialCanvasView, { props: { id }, global });
    await flushPromises();
    await w.get(tid("final")).trigger("loadedmetadata");
    const caption = () => w.get<HTMLInputElement>('[data-testid="caption-C1"]');
    const volume = () => w.get<HTMLInputElement>('[data-testid="voice-gain"]');
    await caption().setValue("New");
    await volume().setValue("1");
    await click(w, "shot-S2");
    expect(caption().element.value).toBe("Original");
    expect(volume().element.value).toBe("0");
    await click(w, "shot-S1");
    expect(caption().element.value).toBe("New");
    expect(volume().element.value).toBe("1");
    await w.get('[data-testid="save-edit"]').trigger("click");
    await flushPromises();
    expect(post.mock.calls[0][1].dialogue).toEqual({
      S1: { captions: { C1: "New" }, gain_db: 1, mute: false, take: "" },
    });
    expect(post.mock.calls[0][1].adjustments).toEqual({});
    w.unmount();
  } finally {
    pause.mockRestore();
    load.mockRestore();
    ctx.mockRestore();
  }
});

it("7c.4 previews separately, adopts just one take and preserves dialogue", async () => {
  const source = localVersion();
  const dialogue = { S2: { captions: { C1: "Keep" }, gain_db: 1, mute: false, take: "" } };
  Object.assign(source.editor!, { pictures_hash: "d".repeat(64), photo_shots: ["S1"], dialogue });
  const pause = vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => undefined);
  const load = vi.spyOn(HTMLMediaElement.prototype, "load").mockImplementation(() => undefined);
  const ctx = vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
  try {
    get.mockResolvedValueOnce({ data: source });
    post.mockResolvedValueOnce({ data: new Blob(["candidate"]) });
    post.mockImplementationOnce(async (_url, body) => ({
      data: { ...source, request_id: body.request_id, project_id: "MCSECOND", parent_version: 1, version: 2 },
    }));
    const w = mount(CommercialCanvasView, { props: { id }, global });
    await flushPromises();
    await w.get(tid("final")).trigger("loadedmetadata");
    const dialog = w.get("dialog").element;
    Object.defineProperties(dialog, { showModal: { value: vi.fn() }, close: { value: vi.fn() } });
    const save = () => w.get<HTMLButtonElement>('[data-testid="save-edit"]');
    await click(w, "shot-S2");
    expect(w.find('option[value="photo"]').exists()).toBe(false);
    await w.get('[data-testid="take-source"]').setValue("video");
    expect(w.get<HTMLButtonElement>('[data-testid="use-take"]').element.disabled).toBe(true);
    await click(w, "shot-S1");
    await w.get('[data-testid="use-take"]').trigger("click");
    expect(save().element.disabled).toBe(false);
    expect(post).not.toHaveBeenCalled();
    await w.get('[data-testid="undo-take"]').trigger("click");
    await flushPromises();
    expect(save().element.disabled).toBe(true);
    await w.get('[data-testid="take-zoom"]').setValue("116");
    await w.get('[data-testid="generate-take"]').trigger("click");
    await flushPromises();
    expect(post.mock.calls[0][0]).toContain("/audition/S1");
    expect(save().element.disabled).toBe(true);
    await w.get('[data-testid="adopt-take"]').trigger("click");
    await click(w, "shot-S2");
    expect(w.find('[data-testid="take-summary"]').exists()).toBe(false);
    expect(save().element.disabled).toBe(false);
    await save().trigger("click");
    await flushPromises();
    expect(post.mock.calls[1][1].pictures).toEqual({
      S1: { source: "photo", motion: "push", zoom: 116, amount: 6, x: 0, y: 0, start_ms: 0, digest: "" },
    });
    expect(post.mock.calls[1][1].dialogue).toEqual(dialogue);
    w.unmount();
  } finally {
    pause.mockRestore();
    load.mockRestore();
    ctx.mockRestore();
  }
});

it("7c.5 edits the picture sequence without shifting dialogue or reusing deleted keys", async () => {
  const source = localVersion();
  const dialogue = { S1: { captions: { C1: "Keep" }, gain_db: 1, mute: false, take: "" } };
  const picture = { source: "photo", motion: "push", zoom: 116, amount: 6, x: 0, y: 0, start_ms: 0, digest: "" };
  Object.assign(source.editor!, { pictures_hash: "d".repeat(64), photo_origins: ["S2"], pictures: { S1: picture }, dialogue });
  const pause = vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => undefined);
  const load = vi.spyOn(HTMLMediaElement.prototype, "load").mockImplementation(() => undefined);
  const ctx = vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
  try {
    get.mockResolvedValueOnce({ data: source });
    post.mockImplementationOnce(async (_url, body) => ({
      data: { ...source, request_id: body.request_id, project_id: "MCSECOND", parent_version: 1, version: 2 },
    }));
    const w = mount(CommercialCanvasView, { props: { id }, global });
    const button = (name: string) => w.get<HTMLButtonElement>('[data-testid="' + name + '"]');
    await flushPromises();
    await w.get(tid("final")).trigger("loadedmetadata");
    await button("delete-shot").trigger("click");
    expect(w.find(tid("shot-S1")).exists()).toBe(false);
    expect(button("delete-shot").element.disabled).toBe(true);
    await button("undo-sequence").trigger("click");
    expect(button("save-edit").element.disabled).toBe(true);
    await button("delete-shot").trigger("click");
    await button("insert-shot").trigger("click");
    expect(w.get(tid("shot-S3")).attributes("aria-current")).toBe("true");
    await button("move-prev").trigger("click");
    await w.get('[data-testid="shot-duration"]').setValue("1.3");
    await button("shorten").trigger("click");
    await button("extend").trigger("click");
    expect(w.find('option[value="photo"]').exists()).toBe(true);
    await button("save-edit").trigger("click");
    await flushPromises();
    expect(post.mock.calls[0][1]).toMatchObject({ sequence: [
      { shot_id: "S3", origin_id: "S2", frames: 39 }, { shot_id: "S2", origin_id: "S2", frames: 30 },
    ], dialogue });
    expect(post.mock.calls[0][1].pictures).toEqual({});
    w.unmount();
  } finally {
    pause.mockRestore();
    load.mockRestore();
    ctx.mockRestore();
  }
});

it("7c.6 edits an outgoing transition in seconds or frames and undoes a move to the end", async () => {
  const source = localVersion();
  source.editor!.pictures_hash = "d".repeat(64);
  const pause = vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => undefined);
  const load = vi.spyOn(HTMLMediaElement.prototype, "load").mockImplementation(() => undefined);
  const ctx = vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
  try {
    get.mockResolvedValueOnce({ data: source });
    post.mockImplementationOnce(async (_url, body) => ({
      data: { ...source, request_id: body.request_id, project_id: "MCSECOND", parent_version: 1, version: 2 },
    }));
    const w = mount(CommercialCanvasView, { props: { id }, global });
    const element = (name: string) => w.get<HTMLInputElement>('[data-testid="' + name + '"]');
    await flushPromises();
    await w.get(tid("final")).trigger("loadedmetadata");
    await element("transition-effect").setValue("fade");
    expect(element("transition-seconds").element.value).toBe("0.3");
    await element("transition-seconds").setValue("0.2");
    await element("transition-plus").trigger("click");
    expect(element("transition-S1").text()).toContain("7f");
    await element("transition-minus").trigger("click");
    await element("move-next").trigger("click");
    expect(w.find('[data-testid="transition-effect"]').exists()).toBe(false);
    await element("undo-sequence").trigger("click");
    expect(element("transition-S1").text()).toContain("6f");
    await element("transition-effect").setValue("");
    expect(element("save-edit").element.disabled).toBe(true);
    await element("undo-sequence").trigger("click");
    await element("save-edit").trigger("click");
    await flushPromises();
    expect(post.mock.calls[0][1].sequence).toEqual([
      { shot_id: "S1", origin_id: "S1", frames: 30, transition: { effect: "fade", frames: 6 } },
      { shot_id: "S2", origin_id: "S2", frames: 30 },
    ]);
    w.unmount();
  } finally {
    pause.mockRestore();
    load.mockRestore();
    ctx.mockRestore();
  }
});

it("7c.7 changes music globally and keeps the effect on its shot through a recut", async () => {
  const source = localVersion();
  const fx = { take: "f".repeat(64), gain_db: -6, offset_frames: 3 };
  Object.assign(source.editor!, {
    music_hash: "a".repeat(64), pictures_hash: "d".repeat(64),
    soundtrack: { music_db: 0, mute_music: false, effects: { S1: fx } },
  });
  const pause = vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => undefined);
  const load = vi.spyOn(HTMLMediaElement.prototype, "load").mockImplementation(() => undefined);
  const ctx = vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
  try {
    get.mockResolvedValueOnce({ data: source });
    post.mockImplementationOnce(async (_url, body) => ({
      data: { ...source, request_id: body.request_id, project_id: "MCSECOND", parent_version: 1, version: 2 },
    }));
    const w = mount(CommercialCanvasView, { props: { id }, global });
    const el = (name: string) => w.get<HTMLInputElement>('[data-testid="' + name + '"]');
    await flushPromises();
    await w.get(tid("final")).trigger("loadedmetadata");
    await el("sound-tab").trigger("click");
    await el("music-mute").setValue(true);
    expect(el("music-gain").element.disabled).toBe(true);
    await el("music-reset").trigger("click");
    await el("effect-remove").trigger("click");
    expect(w.find('[data-testid="effect-S1"]').exists()).toBe(false);
    await el("effect-reset").trigger("click");
    expect(el("save-edit").element.disabled).toBe(true);
    await el("music-gain").setValue("-3");
    await el("effect-offset").setValue("5");
    await el("effect-gain").setValue("-8");
    await el("move-next").trigger("click");
    await click(w, "shot-S2");
    expect(el("music-gain").element.value).toBe("-3");
    expect(w.find('[data-testid="effect-gain"]').exists()).toBe(false);
    await el("save-edit").trigger("click");
    await flushPromises();
    expect(post.mock.calls[0][1].soundtrack).toEqual({
      music_db: -3, mute_music: false, effects: { S1: { ...fx, gain_db: -8, offset_frames: 5 } },
    });
    expect(post.mock.calls[0][1].recordings).toEqual({});
    w.unmount();
  } finally {
    pause.mockRestore();
    load.mockRestore();
    ctx.mockRestore();
  }
});

it("7c.8 changes caption style only in the selected cut and retains it on moves", async () => {
  const source = localVersion();
  source.editor!.pictures_hash = "d".repeat(64);
  const pause = vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => undefined);
  const load = vi.spyOn(HTMLMediaElement.prototype, "load").mockImplementation(() => undefined);
  const ctx = vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
  try {
    get.mockResolvedValueOnce({ data: source });
    post.mockImplementationOnce(async (_url, body) => ({
      data: { ...source, request_id: body.request_id, project_id: "MCSECOND", parent_version: 1, version: 2 },
    }));
    const w = mount(CommercialCanvasView, { props: { id }, global });
    const el = (name: string) => w.get<HTMLInputElement>('[data-testid="' + name + '"]');
    await flushPromises();
    await w.get(tid("final")).trigger("loadedmetadata");
    await el("dialogue-tab").trigger("click");
    await el("caption-box").trigger("click");
    await el("caption-undo").trigger("click");
    expect(el("save-edit").element.disabled).toBe(true);
    await el("caption-warm").trigger("click");
    await el("caption-size").setValue("110");
    await el("caption-x").setValue("45");
    await el("caption-y").setValue("70");
    await click(w, "shot-S2");
    expect(el("caption-original").attributes("aria-pressed")).toBe("true");
    expect(el("caption-size").element.value).toBe("100");
    await el("move-prev").trigger("click");
    await click(w, "shot-S1");
    expect(el("caption-warm").attributes("aria-pressed")).toBe("true");
    expect(el("caption-size").element.value).toBe("110");
    await el("save-edit").trigger("click");
    await flushPromises();
    expect(post.mock.calls[0][1].caption_styles).toEqual({ S1: { preset: "warm", size: 110, x: 45, y: 70 } });
    expect(post.mock.calls[0][1].dialogue).toEqual({});
    w.unmount();
  } finally {
    pause.mockRestore();
    load.mockRestore();
    ctx.mockRestore();
  }
});

it("7c.9 edits start, end and duration in seconds, saving only the changed frames", async () => {
  const source = localVersion();
  source.editor!.cues!.S1[0].end_frame = 24;
  source.editor!.cues!.S1.push({ id: "C2", text: "Next", start_frame: 24, end_frame: 30, crossing: false });
  const pause = vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => undefined);
  const load = vi.spyOn(HTMLMediaElement.prototype, "load").mockImplementation(() => undefined);
  const ctx = vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
  try {
    get.mockResolvedValueOnce({ data: source });
    post.mockImplementationOnce(async (_url, body) => ({
      data: { ...source, request_id: body.request_id, project_id: "MCSECOND", parent_version: 1, version: 2 },
    }));
    const w = mount(CommercialCanvasView, { props: { id }, global });
    const el = (name: string) => w.get<HTMLInputElement>('[data-testid="' + name + '"]');
    await flushPromises();
    await w.get(tid("final")).trigger("loadedmetadata");
    await el("dialogue-tab").trigger("click");
    const field = (key: string) => el("caption-" + key + "-C1");
    await field("start").setValue("0.1");
    expect(field("duration").element.value).toBe("0.7");
    await field("end").setValue("0.9");
    expect(field("end").element.value).toBe("0.8");
    expect(el("timing-S1-C1").find('[role="alert"]').exists()).toBe(true);
    await field("end").setValue("0.6");
    expect(field("duration").element.value).toBe("0.5");
    await field("time-undo").trigger("click");
    expect(el("save-edit").element.disabled).toBe(true);
    await field("start").setValue("0.101");
    await field("duration").setValue("0.4");
    expect(field("end").element.value).toBe("0.5");
    await click(w, "shot-S2");
    expect(field("start").element.value).toBe("1");
    await el("save-edit").trigger("click");
    await flushPromises();
    expect(post.mock.calls[0][1].caption_times).toEqual({ "S1.C1": [[3, 15]] });
    expect(post.mock.calls[0][1].dialogue).toEqual({});
    w.unmount();
  } finally {
    pause.mockRestore();
    load.mockRestore();
    ctx.mockRestore();
  }
});

it("7c.9 keeps both sides of a recut independent and rejoins them on undo", () => {
  const [left, right] = localVersion().editor!.shots;
  const times = replaceInside([[22, 44]], right, [[33, 41]]);
  expect(clip(times, left)).toEqual([[22, 30]]);
  expect(clip(times, right)).toEqual([[33, 41]]);
  expect(replaceInside(times, right, [[30, 44]])).toEqual([[22, 44]]);
});

function withFeedback(source: Version) {
  source.reviews = [{
    id: "round1", version: 1, reviewer: "店主", revoked: true, message: "",
    created_at: "2026-10-01T01:00:00Z", expires_at: "2026-10-02T01:00:00Z",
    feedback: { source: { kind: "link" }, submitted_at: "2026-10-01T02:00:00Z", comments: [
      { category: "字幕", text: "Keep this text", start_ms: 500, end_ms: 1250, spans: [
        { kind: "shot", shot_id: "S1", start_ms: 0, end_ms: 1000 },
        { kind: "shot", shot_id: "S2", start_ms: 1000, end_ms: 2000 },
      ] },
      { category: "声音", text: "Music", start_ms: null, end_ms: null, spans: [] },
    ] },
  }];
  return source;
}

it("7d.2 seeks both sides of an interval and keeps unsaved edits when moving to a whole-film note", async () => {
  const pause = vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => undefined);
  const load = vi.spyOn(HTMLMediaElement.prototype, "load").mockImplementation(() => undefined);
  const ctx = vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
  try {
    const src = withFeedback(localVersion());
    src.editor!.master_id = "MCMASTER";
    get.mockResolvedValueOnce({ data: src });
    const w = mount(CommercialCanvasView, { props: { id }, global });
    await flushPromises();
    const frame = () => w.get<HTMLInputElement>(tid("seek")).element.value;
    const edit = () => w.get('[data-testid="edit-note"]').trigger("click");
    await w.get('[data-testid="note-time"]').trigger("click");
    expect(frame()).toBe("15");
    await w.findAll('[data-testid="note-span"]')[1].trigger("click");
    expect(frame()).toBe("30");
    await edit();
    await flushPromises();
    await w.get(tid("final")).trigger("loadedmetadata");
    expect(frame()).toBe("30");
    const caption = () => w.get<HTMLInputElement>('[data-testid="caption-C1"]');
    await caption().setValue("Adjusted");
    await w.get('[data-testid="next-note"]').trigger("click");
    await edit();
    expect(w.get('[data-testid="sound-tab"]').attributes("aria-pressed")).toBe("true");
    expect(frame()).toBe("30");
    expect(w.find('[data-testid="note-time"]').exists()).toBe(false);
    await w.get('[data-testid="dialogue-tab"]').trigger("click");
    expect(caption().element.value).toBe("Adjusted");
    expect(post).not.toHaveBeenCalled();
    w.unmount();
  } finally {
    pause.mockRestore();
    load.mockRestore();
    ctx.mockRestore();
  }
});

it("7d.2 keeps handling separate from media, including failed changes on an MP4-only version", async () => {
  const source = withFeedback({ ...version(), mode: "whole", shots: [], timeline: [] });
  source.reviews![0].feedback!.comments[0].spans = [];
  get.mockResolvedValueOnce({ data: source });
  const w = mount(CommercialCanvasView, { props: { id }, global });
  await flushPromises();
  expect(w.find('[data-testid="edit-note"]').exists()).toBe(false);
  await w.get('[data-testid="note-time"]').trigger("click");
  expect(w.get<HTMLInputElement>(tid("seek")).element.value).toBe("500");
  const status = w.get<HTMLSelectElement>('[data-testid="note-status"]');
  post.mockResolvedValueOnce({ data: { status: "working", actor_id: "editor", at: "2026-10-01T03:00:00Z" } });
  await status.setValue("working");
  await flushPromises();
  expect(post.mock.calls[0].slice(0, 2)).toEqual([
    "/api/v1/web/commercial/orders/O1/reviews/round1/comments/0/status", { status: "working" },
  ]);
  expect(status.element.value).toBe("working");
  post.mockRejectedValueOnce(new Error("offline"));
  await status.setValue("done");
  await flushPromises();
  expect(status.element.value).toBe("working");
  expect(w.get('[data-testid="review-queue"] [role=alert]').text()).toBeTruthy();
  expect(w.text()).toContain("Keep this text");
});

it("7d.3 resubmits to the same reviewer and shows the version-specific receipt separately from final approval", async () => {
  const original = withFeedback(version());
  const old = { ...original.reviews![0], revoked: false };
  const revised = { ...version(), project_id: "MCSECOND", version: 2, parent_version: 1 };
  const initial = { ...state([revised, original]), reviews: [old], active_review_id: old.id,
    reviewers: { 1: [old.reviewer], 2: ["另一人", old.reviewer] } };
  const ack = { ...old, id: "round2", version: 2, previous_version: 1, feedback: null,
    confirmed_at: "2026-10-01T03:00:00Z" };
  get.mockImplementation(async (url: string) => {
    if (url.endsWith("/versions")) return { data: post.mock.calls.length ?
      { ...initial, active_review_id: ack.id, reviews: [ack, { ...old, revoked: true }] } : initial };
    if (url.includes("/media/")) return { data: new Blob(["media"]) };
    throw Error(url);
  });
  post.mockResolvedValueOnce({ data: ack });
  const scroll = vi.spyOn(HTMLElement.prototype, "scrollIntoView").mockImplementation(() => undefined);
  try {
    const w = await open(false);
    await w.get('[data-testid="resend"]').trigger("click");
    const desk = w.get('[data-testid="review-desk"]');
    expect(desk.text()).toContain("重新送审 V2");
    expect(post).not.toHaveBeenCalled();
    await desk.get("fieldset button.primary").trigger("click");
    await flushPromises();
    expect(post.mock.calls[0][1]).toMatchObject({ previous_id: old.id, version: 2, reviewer: old.reviewer });
    expect(desk.get('[data-testid="revision-receipt"]').text()).toContain("已确认 V2 的修改");
    expect(w.text()).toContain("仅确认修改结果，不代表终审或交付。");
  } finally { scroll.mockRestore(); }
});

it("only offers a final package for a permitted approver after all comments are resolved", async () => {
  for (const [authorized, unresolved] of [[false, 0], [true, 1], [true, 0]] as const) {
    get.mockResolvedValueOnce({data:{...state([version()]), approver:"店主", reviews:[], unresolved,
      reviewers:{1: authorized ? ["店主"] : []}}});
    const w = await open(false);
    const ready = authorized && !unresolved;
    expect(w.find('[data-testid="disclosure"]').exists()).toBe(ready);
    if (ready) {
      await w.get('[data-testid="disclosure"]').setValue("AI");
      expect(w.get('[data-testid="preview-package"]').attributes("disabled")).toBeUndefined();
    }
    w.unmount();
  }
});
