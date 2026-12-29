import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { enableAutoUnmount, flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import type { Merchant, Order, Grant } from "@/api/merchant";
import type { Brief, Draft, Media, WriteRequest } from "@/api/brief";
import { useAuthStore } from "@/stores/auth";
import MerchantView from "@/views/MerchantView.vue";
import BriefPanel from "@/components/merchant/BriefPanel.vue";
import { setupLocale, txServer } from "@/i18n";

const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("@/api/client", () => ({ default: { get, post } }));
enableAutoUnmount(afterEach);

const base = "/api/v1/web";
const orders = base + "/commercial/orders";
const brief = orders + "/O1/briefs";
const media = orders + "/O1/brief-media";
const identity = { workspace_id: "WS", actor_id: "USR" };
const marker = 'brief.pending:["WS","USR","O1"]';
const grant: Grant = {
  kind: "manual", id: "G", selected: true, effective: ["production"], revoked: [], owner: "门店",
  name: "实拍", production: true, source_id: "STORE1", evidence_ref: "DOC1", source_digest: "",
  services: [], reviewers: [], expires_on: "2099-01-01", showcase: false, withdrawals: [], removable: true, blocked_reason: "",
};
const image: Media = { kind: "image", grant_id: "P", media_id: "a".repeat(64), name: "杯子", width: 360, height: 640, duration_ms: 0, has_audio: false };
const clip: Media = { ...image, kind: "clip", grant_id: "G", media_id: "b".repeat(64), name: "STORE1", duration_ms: 2000, width: 1080, has_audio: true };
const shot = (duration_ms: number) => ({
  duration_ms, source: "" as const, visual: "", caption: "", media_id: "", grant_id: "", narration: "",
  keep_audio: false, trim_start_ms: 0, trim_end_ms: 0, framing: "" as const, shortage: "reject" as const, verified: false,
});
const draft = (): Draft => ({
  path: "story", product: "桂花拿铁", audience: "上班族", moment: "",
  mode: "none", cta: "", voice_mode: "", voice_grant_id: "", opinions: "", claims: [],
  price_type: "", unit: "", conditions: "", price_card: false, card_ms: 0, transition_ms: 0, tail_ms: 0,
  shots: [3000, 4000, 3400].map(shot), existing_ref: "", existing_grant_id: "", existing_duration_ms: 0, existing_verified: false,
});
let shop: Merchant, order: Order, live: Brief, items: Media[];
const response = (data: unknown) => ({ data });
function deferred<T>() {
  let resolve!: (r: T) => void;
  const promise = new Promise<T>(done => resolve = done);
  return { promise, resolve };
}
function saved(body: WriteRequest): Brief {
  const action = body.action;
  const version = live.version + 1;
  return {
    ...live, version, draft: body.draft, status: action === "save" ? "draft" : action === "confirm" ? "confirmed" : "cancelled",
    history: [...live.history, { version, action, actor_id: live.actor_id, at: "2030-01-01" }],
    receipt: { request_id: body.request_id, version },
  };
}
function preview(d: Draft): Brief {
  const main_ms = d.path === "existing" ? d.existing_duration_ms : d.shots.reduce((acc, x) => acc + x.duration_ms, 0);
  const total_ms = main_ms + d.card_ms - d.transition_ms + d.tail_ms;
  const over_ms = Math.max(total_ms - 15000, 0);
  return { ...live, draft: d, preview_hash: "f".repeat(64), can_confirm: !over_ms,
    effective_cta: d.cta || (d.mode === "commerce" ? "点击下方小黄车" : ""),
    timeline: { main_ms, card_ms: d.card_ms, transition_ms: d.transition_ms, tail_ms: d.tail_ms, total_ms, over_ms, limit_ms: 15000 },
    missing: over_ms ? ["超过约定时长"] : [], warnings: [] };
}
beforeEach(async () => {
  await setupLocale("zh");
  setActivePinia(createPinia());
  vi.resetAllMocks();
  sessionStorage.clear();
  items = [image];
  shop = { ...identity, readonly: false, revision: 2, profile: { name: "小馆", audience: "上班族", industry: "", cta: "visit",
    tone: "", brand_id: "", forbidden: "", asset_scope: "" }, members: [], sources: [], source_changed: false };
  order = { ...identity, id: "O1", revision: 7, profile: shop.profile, profile_revision: 1, profile_changed: false,
    status: "production", source_changed: false, history: [], missing: [], grants: [grant, { ...grant, kind: "product", id: "P", source_id: "CUP" }],
    fields: { product: "桂花拿铁", price_cny: "19.90", promo_start: "", promo_end: "", timezone: "Asia/Shanghai",
      seconds: 15, rounds: 0, budget_cny: "0.00", fee_mode: "free", goal: "到店", contact_ref: "A", assignee_id: "USR",
      approver_code: "B", due_date: "", product_id: "", request_text: "", channel: "抖音" } };
  live = { ...identity, order_id: order.id, revision: order.revision, facts: order.fields, scope: order.grants,
    store_name: shop.profile.name, profile_revision: 2, readonly: false, draft: draft(), history: [], status: "draft", version: 0,
    timeline: { main_ms: 10400, card_ms: 0, transition_ms: 0, tail_ms: 0, total_ms: 10400, over_ms: 0, limit_ms: 15000 },
    missing: [], warnings: [], purchase_authorized: false, final_approved: false,
    preview_hash: "", effective_cta: "", can_confirm: false, visual_hash: "", facts_hash: "", scope_hash: "" };
  get.mockImplementation(async (url: string) => {
    if (url === brief) return response(live);
    if (url === media) return response({ workspace_id:shop.workspace_id, actor_id:shop.actor_id, order_id: order.id, revision: order.revision, items });
    if (url.startsWith(media + "/")) return response(new Blob(["mock"], { type: "image/png" }));
    if (url === base + "/merchant") return response(shop);
    if (url === orders + "/O1") return response(order);
    if (url === orders) return response({ ...identity, orders: [order], counts: { materials: 0, production: 1, feedback: 0, delivery: 0 } });
    throw Error("Unexpected GET " + url);
  });
  post.mockImplementation(async (url: string, body: WriteRequest) => {
    if (url === brief + "/preview") return response(preview(body.draft));
    if (url === brief) {
      live = saved(body);
      return response(live);
    }
    throw Error("Unexpected POST " + url);
  });
});

async function open() {
  const w = mount(BriefPanel, { props: { order, shop } });
  await flushPromises();
  return w;
}
type Panel = Awaited<ReturnType<typeof open>>;
async function button(w: Panel, text: string) {
  const button = w.findAll("button").find(b => b.text() === text);
  expect(button, text + " · " + w.text()).toBeTruthy();
  await button!.trigger("click");
  await flushPromises();
}
async function inspect(w: Panel) {
  await w.get("[data-testid=brief-preview]").trigger("click");
  await flushPromises();
}
async function checks(w: Panel) {
  await button(w, "确认脚本");
  for (const k of ["script", "scope", "budget"]) await w.get('[name="'+k+'_checked"]').setValue(true);
}

describe("B01–B04 · store brief workflow", () => {
  it("renders the Russian brief and timing notices while keeping the shop’s text", async () => {
    await setupLocale("ru");
    try {
      items = [{ ...image, name: "杯子 · 图 1" }];
      live.draft.shots[0].source = "image";
      const w = await open();
      expect(w.text()).toContain("Бриф заведения и сценарий");
      expect(w.get("[data-testid=brief-preview]").text()).toBe("Проверить и посмотреть");
      expect(txServer("第2镜末帧定格 1000 毫秒，环境音不拉长")).toMatch(/кадре 2 .*1000 мс/);
      expect(txServer("桂花拿铁")).toBe("桂花拿铁");
      await button(w, "Описать три кадра");
      expect(w.get("[name=shot-media]").text()).toContain("杯子 · Изображение 1");
      post.mockRejectedValueOnce({ response: { status: 422, data: { detail: "第1镜请填写画面与时长；第2镜请填写画面与时长" } } });
      await inspect(w);
      expect(w.get("[role=alert]").text()).toMatch(/кадра 1\s+Укажите изображение и длительность кадра 2/);
    } finally {
      await setupLocale("zh");
    }
  });

  it("keeps shot indices, freeze times and the need for evidence in English", async () => {
    await setupLocale("en");
    try {
      expect(txServer("第2镜末帧定格 1000 毫秒，环境音不拉长")).toMatch(/Shot 2 .*1000 ms.*Ambient audio/);
      expect(txServer("折扣或赠送承诺须单列为有依据的卖点")).toMatch(/discount.*evidence/);
    } finally {
      await setupLocale("zh");
    }
  });

  it("opens from the merchant order, asks three questions and submits nothing automatically", async () => {
    const auth = useAuthStore();
    auth.me = { user_id: "USR", workspace: { id: "WS", name: "小馆" }, merchant_enabled: true,
      is_admin: false, via_token: false, username: "USR", display_name: "" };
    const w = mount(MerchantView);
    await flushPromises();
    await w.get("[data-testid=order-item]").trigger("click");
    await flushPromises();
    await w.get("[data-testid=brief-open]").trigger("click");
    await flushPromises();
    for (const line of ["想推什么", "想让谁看到", "最想拍哪一幕"]) expect(w.text()).toContain(line);
    expect(get.mock.calls.filter(([url]) => url.includes("brief")).map(c => c[0])).toEqual([brief, media]);
    expect(post).not.toHaveBeenCalled();
    await w.get("[name=moment]").setValue("倒奶");
    await w.get("[data-testid=order-back]").trigger("click");
    expect(w.text()).toContain("放弃更改并返回");
    expect(w.find("[data-testid=brief-panel]").exists()).toBe(true);
  });

  it.each(["local_store","commerce","none"])("B01 preserves an explicit %s path and empty guidance without a price", async mode => {
    order.fields.price_cny = "";
    const w = await open();
    await w.get("[name=mode]").setValue("commerce");
    await w.get("[name=cta]").setValue("促销");
    await w.get("[name=mode]").setValue(mode === "commerce" ? "none" : mode);
    if (mode === "commerce") await w.get("[name=mode]").setValue(mode);
    expect(w.find("[name=price-card]").exists()).toBe(false);
    expect(w.find("[name=cta]").exists()).toBe(mode !== "none");
    await inspect(w);
    expect(post).toHaveBeenCalledTimes(1);
    expect(post).toHaveBeenCalledWith(brief + "/preview", expect.objectContaining({
      ...identity, expected_revision: 7, expected_version: 0, expected_profile_revision: 2,
      draft: expect.objectContaining({ mode, cta: "", price_card: false, card_ms: 0, transition_ms: 0 }),
    }), expect.anything());
    expect(w.text().includes("小黄车")).toBe(mode === "commerce");
    expect(w.text()).not.toMatch(/促销|↓|无引导 · 无引导/);
    if (mode === "local_store") expect(w.text()).toContain("到店 · 无引导");
  });

  it("B02 binds a claim to approved evidence and preserves internal client notes", async () => {
    const w = await open();
    await w.get("[name=moment]").setValue("倒奶");
    await w.get("[name=opinions]").setValue("店主希望只展示原杯");
    await w.get("[data-testid=claim-new]").trigger("click");
    await w.get("[name=claim]").setValue("当日烘焙");
    await w.get("[name=evidence]").setValue("店主核实门店实拍");
    await w.get("[name=claim-grant]").setValue("P");
    await inspect(w);
    await button(w, "保存草稿");
    expect(post.mock.calls[1][1]).toMatchObject({ preview_hash: "f".repeat(64), script_checked: false, scope_checked: false,
      budget_checked: false, draft: { moment: "倒奶", opinions: "店主希望只展示原杯", claims: [{ text: "当日烘焙", evidence: "店主核实门店实拍", grant_id: "P" }] } });
    expect(w.text()).toContain("当日烘焙");
  });

  it("B03 separates image choices and footage and resets approval when the shot changes", async () => {
    items.push(clip);
    const w = await open();
    await button(w, "填写三镜");
    await w.get("[name=voice-mode]").setValue("visual");
    expect(w.findAll("[name=narration]")).toHaveLength(0);
    const card = w.get("[data-testid=shot-1]");
    await card.get("[name=shot-source]").setValue("image");
    expect(card.get("[name=shot-media]").text()).not.toContain("STORE1");
    await card.get("[name=shot-media]").setValue("P/" + image.media_id);
    await card.get("[name=visual]").setValue("真实杯型");
    await card.get("[name=verified]").setValue(true);
    await card.get("[name=shot-source]").setValue("clip");
    expect(card.get("[name=shot-media]").text()).not.toContain("杯子");
    await card.get("[name=shot-media]").setValue("G/" + clip.media_id);
    expect(card.text()).toContain("横版");
    expect(card.text()).toContain("片段少 1 秒");
    expect((card.get("[name=verified]").element as HTMLInputElement).checked).toBe(false);
    await card.get("[name=framing]").setValue("fit");
    await card.get("[name=shortage]").setValue("freeze");
    await card.get("[name=keep_audio]").setValue(true);
    await card.get("[name=verified]").setValue(true);
    await inspect(w);
    expect(post.mock.calls[0][1].draft.shots[0]).toMatchObject({
      source: "clip", grant_id: "G", media_id: clip.media_id, trim_end_ms: 2000,
      framing: "fit", shortage: "freeze", keep_audio: true, verified: true,
    });
    expect(get.mock.calls.some(([url]) => url.includes(clip.media_id))).toBe(false);
  });

  it("B03 keeps the exact raw file and request ID on upload retry, never posts through the image library", async () => {
    const w = await open();
    await w.get("[name=moment]").setValue("门店");
    await button(w, "填写三镜");
    await w.get("[name=clip-grant]").setValue("G");
    const fileInput = w.get("[name=clip-file]");
    const file = new File(["mock"], "clip.mov", { type: "video/quicktime" });
    Object.defineProperty(fileInput.element, "files", { value: [file] });
    await fileInput.trigger("change");
    post.mockRejectedValueOnce({response:{ status:503 }}).mockResolvedValueOnce(response(clip));
    await button(w, "核验并导入实拍");
    expect(w.vm.canLeave()).toBe(false);
    await flushPromises();
    await button(w, "继续编辑");
    await button(w, "用原请求重试");
    expect(post).toHaveBeenCalledTimes(2);
    expect(post.mock.calls[1]).toEqual(post.mock.calls[0]);
    expect(post.mock.calls[1]).toMatchObject([media,file,{params:{...identity, grant_id:"G",expected_revision:7},headers:{"Content-Type":"video/quicktime"}}]);
    expect(w.text()).toContain("实拍已登记");
    await w.get("[name=shot-source]").setValue("clip");
    expect(w.get("[name=shot-media]").text()).toContain("STORE1");
  });

  it("B04 presents 15 then 17 seconds and blocks confirmation when over the cap", async () => {
    const w = await open();
    await w.get("[name=price-card]").setValue(true);
    await inspect(w);
    expect(w.get("[data-testid=brief-total]").text()).toBe("15 秒");
    await button(w, "三镜脚本");
    await w.get("[name=tail]").setValue(2);
    await inspect(w);
    expect(w.get("[data-testid=brief-total]").text()).toBe("17 秒");
    expect(w.text()).toContain("超出 2 秒");
    expect(w.findAll("button").some(b => b.text() === "确认脚本")).toBe(false);
    expect(post.mock.calls.map(c => c[0])).toEqual([brief+"/preview",brief+"/preview"]);
  });

  it("checks each condition explicitly, allows backing out, confirms once then cancels the saved version", async () => {
    const w = await open();
    await inspect(w);
    await button(w, "确认脚本");
    expect(w.get("[data-testid=brief-confirm]").attributes("disabled")).toBeDefined();
    await w.get("[name=script_checked]").setValue(true);
    await button(w, "暂不确认");
    expect(post).toHaveBeenCalledTimes(1);
    await checks(w);
    const target = w.get("[data-testid=brief-confirm]");
    await Promise.all([target.trigger("click"), target.trigger("click")]);
    await flushPromises();
    expect(post).toHaveBeenCalledTimes(2);
    expect(post.mock.calls[1][1]).toMatchObject({ action:"confirm", expected_version:0,script_checked:true,scope_checked:true,budget_checked:true });
    expect(w.text()).toContain("脚本已确认");
    await button(w, "取消确认");
    await button(w, "确定取消确认");
    expect(post.mock.calls[2][1]).toMatchObject({action:"cancel",preview_hash:"",expected_version:1,script_checked:false});
    expect(w.text()).toContain("已取消确认");
  });

  it("accepts an existing video without drafting or importing footage", async () => {
    const w = await open();
    await w.get("[name=brief-product]").setValue("旧活动 9.9 元");
    await w.get("[name=moment]").setValue("旧镜头");
    await button(w, "补录已有成片");
    expect(w.text()).not.toContain("旧活动");
    await button(w, "填写原稿来源");
    expect(w.find("[name=shot-source]").exists()).toBe(false);
    await w.get("[name=existing-ref]").setValue("MAIN-1");
    await w.get("[name=existing-duration]").setValue(15);
    await w.get("[name=existing-grant]").setValue("G");
    await w.get("[name=existing-verified]").setValue(true);
    await inspect(w);
    expect(post.mock.calls[0][1].draft).toMatchObject({path:"existing",shots:[],voice_mode:"",existing_verified:true,
      existing_grant_id:"G",existing_ref:"MAIN-1",existing_duration_ms:15000,tail_ms:0,price_card:false,
      product:order.fields.product, moment:"",audience:""});
    await button(w,"需求与事实");
    await button(w,"新写三镜");
    expect((w.get("[name=brief-product]").element as HTMLInputElement).value).toBe("旧活动 9.9 元");
    expect((w.get("[name=moment]").element as HTMLInputElement).value).toBe("旧镜头");
  });
});

describe("brief version, identity and recovery boundaries", () => {
  it("clears old price metadata explicitly after a price is removed, leaves history intact and requires fresh visual checks", async () => {
    live.version = 1;
    live.status = "stale";
    live.changed = true;
    live.history = [{ version:1, action:"confirm", actor_id:"USR", at:"2030-01-01" }];
    Object.assign(live.draft, { price_type:"promo", unit:"杯", price_card:true, card_ms:5000, transition_ms:400 });
    Object.assign(live.draft.shots[0], { source:"image", grant_id:"P", media_id:image.media_id, visual:"杯子", verified:true });
    const old = { ...live, facts: { ...order.fields }, status:"confirmed", changed:false, historical:true, readonly:true };
    order.fields.price_cny = "";
    const w = await open();
    expect(w.text()).toContain("旧确认不再适用");
    await button(w, "历史版本");
    get.mockResolvedValueOnce(response(old));
    await button(w, "v1 · 确认脚本 · USR · 2030-01-01");
    expect(w.text()).toContain("该版只供查阅");
    expect(w.text()).toContain("19.90");
    expect(w.find("[data-testid=brief-preview]").exists()).toBe(false);
    await button(w, "需求与事实");
    expect(w.find("[name=price-card]").exists()).toBe(false);
    await button(w, "清除旧价格资料");
    await button(w, "填写三镜");
    expect((w.get("[name=verified]").element as HTMLInputElement).checked).toBe(false);
    await inspect(w);
    expect(post.mock.calls[0][1].draft).toMatchObject({price_type:"",unit:"",price_card:false,card_ms:0,transition_ms:0});
    expect(old.draft.price_card).toBe(true);
    expect(old.draft.shots[0].verified).toBe(true);
  });

  it("does not carry checks across template changes, and removes hidden voice fields", async () => {
    live.draft.shots = [{ ...shot(3000),source:"image",grant_id:"P",media_id:image.media_id,visual:"杯子",verified:true }];
    const w = await open();
    await button(w, "补录已有成片");
    await button(w, "新写三镜");
    await button(w, "填写三镜");
    expect(w.findAll("[name=verified]")).toHaveLength(3);
    expect((w.get("[name=verified]").element as HTMLInputElement).checked).toBe(false);
    await w.get("[name=voice-mode]").setValue("provided");
    await w.get("[name=voice-grant]").setValue("G");
    await w.get("[name=narration]").setValue("季节限定");
    await w.get("[name=voice-mode]").setValue("record");
    expect(w.find("[name=voice-grant]").exists()).toBe(false);
    expect((w.get("[name=narration]").element as HTMLTextAreaElement).value).toBe("季节限定");
    await w.get("[name=voice-mode]").setValue("visual");
    await inspect(w);
    expect(post.mock.calls[0][1].draft).toMatchObject({voice_mode:"visual",voice_grant_id:""});
    expect(post.mock.calls[0][1].draft.shots[0].narration).toBe("");
  });

  it("preserves millisecond precision, does not silently clamp and resets freeze approval on a new trim", async () => {
    items.push(clip);
    const w = await open();
    await button(w,"填写三镜");
    const card = w.get("[data-testid=shot-1]");
    await card.get("[name=shot-source]").setValue("clip");
    await card.get("[name=shot-media]").setValue("G/"+clip.media_id);
    await card.get("[name=visual]").setValue("门店");
    await card.get("[name=shortage]").setValue("freeze");
    await card.get("[name=verified]").setValue(true);
    await card.get("[name=trim-start]").setValue(0.213);
    expect((card.get("[name=shortage]").element as HTMLSelectElement).value).toBe("reject");
    expect((card.get("[name=verified]").element as HTMLInputElement).checked).toBe(false);
    await card.get("[name=duration]").setValue(600.02);
    expect(card.text()).toContain("请输入 0 至 600 秒");
    expect((card.get("[name=duration]").element as HTMLInputElement).value).toBe("600.02");
    await card.get("[name=duration]").setValue(1.787);
    await inspect(w);
    expect(post.mock.calls[0][1].draft.shots[0]).toMatchObject({duration_ms:1787,trim_start_ms:213,trim_end_ms:2000,shortage:"reject",verified:false});
  });

  it("retains only a scoped ID in session storage and retries the exact request after remount", async () => {
    const w = await open();
    await w.get("[name=opinions]").setValue("内部意见");
    await inspect(w);
    post.mockRejectedValueOnce(new Error("timeout"));
    await button(w,"保存草稿");
    const original = post.mock.calls[1][1];
    expect(sessionStorage.getItem(marker)).toBe("brief:" + original.request_id);
    w.unmount();
    const next = await open();
    await button(next, "用原请求重试");
    expect(post.mock.calls[2][1]).toEqual(original);
    expect(next.text()).toContain("已核实原请求");
    expect(sessionStorage.getItem(marker)).toBeNull();
  });

  it("never installs a late result under another actor and coalesces in-flight retries", async () => {
    const w = await open();
    await inspect(w);
    const first = deferred<ReturnType<typeof response>>();
    post.mockReturnValueOnce(first.promise);
    await button(w, "保存草稿");
    const result = saved(post.mock.calls[1][1]);
    w.unmount();
    const reopened = await open();
    expect(reopened.text()).toContain("正在保存");
    expect(reopened.find("[data-testid=brief-preview]").exists()).toBe(false);
    reopened.unmount();
    shop = { ...shop, actor_id:"OTHER" };
    live = { ...live, actor_id:"OTHER" };
    order = { ...order, actor_id:"OTHER" };
    const second = await open();
    first.resolve(response(result));
    await flushPromises();
    expect(second.text()).not.toMatch(/正在保存|v1 ·|已核实原请求/);
    expect(second.find("[data-testid=brief-preview]").exists()).toBe(true);
    expect(post).toHaveBeenCalledTimes(2);
    expect(sessionStorage.getItem(marker)).toBeNull();
  });

  it.each(["brief", "clip"])("uses exact %s receipt lookup after full reload and never resubmits", async kind => {
    const id = "id-123456";
    sessionStorage.setItem(marker, kind + ":" + id);
    if (kind === "brief") get.mockResolvedValueOnce(response({ ...identity, order_id:"O1",request_id:id,found:true,version:1 }));
    else items.push({ ...clip,request_id:id });
    const w = await open();
    expect(get.mock.calls[0][0]).toBe(kind === "brief" ? brief + "/requests/" + id : media);
    expect(post).not.toHaveBeenCalled();
    expect(sessionStorage.getItem(marker)).toBeNull();
    expect(w.text()).toContain("已核实原请求");
  });

  it("expires the confirmation when the scope changes or a 409 is returned", async () => {
    const w = await open();
    await inspect(w);
    await checks(w);
    post.mockRejectedValueOnce({response:{status:409}});
    await button(w,"确认这一版脚本");
    expect(w.text()).toContain("请回到工单刷新");
    expect(w.find("[data-testid=brief-confirm]").exists()).toBe(false);
    expect(sessionStorage.getItem(marker)).toBeNull();
    w.unmount();
    const next = await open();
    post.mockResolvedValueOnce(response({...preview(draft()),scope_hash:"different"}));
    await inspect(next);
    expect(next.text()).toContain("请回到工单刷新");
    expect(next.find("[data-testid=brief-confirm]").exists()).toBe(false);
  });

  it("reads a disabled workspace without fetching media, restoring a write or allowing edits", async () => {
    shop.readonly = live.readonly = true;
    sessionStorage.setItem(marker,"clip:12345678");
    const w = await open();
    expect(w.find("[data-testid=brief-preview]").exists()).toBe(false);
    expect(w.find("[data-testid=brief-summary]").exists()).toBe(true);
    expect(get.mock.calls.map(c => c[0])).toEqual([brief]);
    expect(post).not.toHaveBeenCalled();
  });
});

describe("independent approval and source identity", () => {
  it.each([
    { visual_changed:false, scope_changed:false, preserve:true },
    { visual_changed:true, scope_changed:false, preserve:false },
    { visual_changed:false, scope_changed:true, preserve:false },
  ])("retains only matching fidelity ticks when visual=$visual_changed, scope=$scope_changed", async row => {
    Object.assign(live, { ...row, status:"stale", changed:true, facts_changed:true, version:3 });
    Object.assign(live.draft.shots[0],{source:"image",media_id:image.media_id,grant_id:"P",visual:"杯子",verified:true});
    const w = await open();
    expect(w.text()).toContain("旧确认不再适用");
    expect(w.find("[data-testid=brief-confirm]").exists()).toBe(false);
    await button(w,"三镜脚本");
    expect((w.get("[name=verified]").element as HTMLInputElement).checked).toBe(row.preserve);
    await inspect(w);
    await button(w,"确认脚本");
    for (const field of ["script","scope","budget"]) {
      expect((w.get("[name="+field+"_checked]").element as HTMLInputElement).checked).toBe(false);
    }
    expect(w.get("[data-testid=brief-confirm]").attributes("disabled")).toBeDefined();
    expect(post).toHaveBeenCalledTimes(1);
  });

  it("keeps independently approved copies of the same footage and resets checks when changing grants", async () => {
    order.grants.push({ ...grant,id:"G2",source_id:"STORE2" });
    items.push(clip);
    const w = await open();
    await button(w,"填写三镜");
    const card = w.get("[data-testid=shot-1]");
    await card.get("[name=shot-source]").setValue("clip");
    await card.get("[name=shot-media]").setValue("G/"+clip.media_id);
    await card.get("[name=visual]").setValue("门店招牌");
    await card.get("[name=verified]").setValue(true);
    await w.get("[name=clip-grant]").setValue("G2");
    const field = w.get("[name=clip-file]");
    Object.defineProperty(field.element, "files", {value:[new File(["mock"],"clip.mp4")]});
    await field.trigger("change");
    post.mockResolvedValueOnce(response({...clip,grant_id:"G2",name:"STORE2"}));
    await button(w,"核验并导入实拍");
    expect(card.get("[name=shot-media]").text()).toContain("STORE1");
    expect(card.get("[name=shot-media]").text()).toContain("STORE2");
    expect((card.get("[name=shot-media]").element as HTMLSelectElement).value).toBe("G/"+clip.media_id);
    await card.get("[name=shot-media]").setValue("G2/"+clip.media_id);
    expect((card.get("[name=verified]").element as HTMLInputElement).checked).toBe(false);
  });

  it("makes AI an explicit intent tied to an authorized image, with no production action", async () => {
    items.push(clip);
    const w = await open();
    await button(w,"填写三镜");
    const card = w.get("[data-testid=shot-1]");
    expect(card.find("[name=shot-media]").exists()).toBe(false);
    expect(card.get("[name=verified]").attributes("disabled")).toBeDefined();
    await card.get("[name=shot-source]").setValue("ai");
    expect(card.text()).toContain("待生成 · 未采购");
    expect(card.get("[name=shot-media]").text()).not.toContain("STORE1");
    await card.get("[name=shot-media]").setValue("P/"+image.media_id);
    await card.get("[name=visual]").setValue("展示杯口");
    await card.get("[name=verified]").setValue(true);
    await inspect(w);
    expect(post.mock.calls.map(c => c[0])).toEqual([brief+"/preview"]);
    expect(post.mock.calls[0][1].draft.shots[0]).toMatchObject({source:"ai",grant_id:"P",media_id:image.media_id,verified:true});
    await button(w,"三镜脚本");
    await w.get("[name=shot-source]").setValue("");
    await inspect(w);
    expect(post.mock.calls[1][1].draft.shots[0]).toMatchObject({source:"",grant_id:"",media_id:"",verified:false});
  });
});

describe("brief evidence and receipt verification", () => {
  it("gives the server's unverified decision priority over a previously checked source", async () => {
    Object.assign(live.draft, { path:"existing", shots:[], existing_ref:"REEL1", existing_verified:true,
      existing_grant_id:"G", existing_duration_ms:15000 });
    Object.assign(live,{ version:1, unverified:true, readonly:true });
    const w = await open();
    expect(w.text()).toContain("未核实");
    expect(w.text()).not.toContain("已核对");
  });

  it("rejects a mismatched receipt and retries with the same request identity", async () => {
    const w = await open();
    await inspect(w);
    post.mockResolvedValueOnce(response({ ...live,version:1,receipt:{ request_id:"another",version:1 } }));
    await button(w,"保存草稿");
    expect(w.find("[data-testid=brief-pending]").exists()).toBe(true);
    expect(sessionStorage.getItem(marker)).toBe("brief:"+post.mock.calls[1][1].request_id);
    await button(w,"用原请求重试");
    expect(post.mock.calls[1][1]).toEqual(post.mock.calls[2][1]);
    expect(sessionStorage.getItem(marker)).toBeNull();
  });
});
