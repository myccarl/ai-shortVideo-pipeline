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
import { locate } from "@/components/commercial/labels";
import router from "@/router";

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
    post.mockResolvedValueOnce({ data: { ...check(), existing_project_id: id } });
    await click(w, "inspect");
    expect(w.text()).toContain("打开现有画布");
    expect(w.getComponent(RouterLinkStub).props("to")).toEqual({ name: "commercial-canvas", params: { id } });
    expect(w.find(tid("confirm")).exists()).toBe(false);
    expect(post).toHaveBeenCalledTimes(1);
  });
  it("compares changing durations and prices and requires an explicit new cut", async () => {
    get.mockResolvedValueOnce({ data: state([{ ...version(), duration_ms: 15000,
      card: { name: "尾卡", price: "19.90", note: "", cta: "", points: [] }, fingerprint: "b".repeat(64) }]) });
    post.mockResolvedValueOnce({ data: { ...check(), card: { name: "尾卡", price: "16.90", note: "", cta: "", points: [] } } });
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
    post.mockResolvedValueOnce({ data: { ...check(), mode: "whole", variant: "upload", job_id: "", shots: [], fingerprint: "u" } });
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
    expect(get).toHaveBeenCalledTimes(3);
    expect(w.find("img").exists()).toBe(true);
  });
});
