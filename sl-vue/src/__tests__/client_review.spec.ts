import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { setupLocale } from "@/i18n";
import ReviewPage from "@/review/ReviewPage.vue";

const id = "1".repeat(32);
const key = "a".repeat(64);
const sample = { shop: "样例店", product: "咖啡", version: 8, duration_ms: 30000, submitted: false,
  expires_at: "2038-01-01T00:00:00Z" };
const api = vi.fn();
const answer = (data: unknown, status = 200) => ({ status, ok: status === 200, json: async () => data });
const view = (name = id) => mount(ReviewPage, { props: { id: name } });

beforeEach(() => {
  vi.stubGlobal("fetch", api);
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => undefined);
  vi.spyOn(HTMLElement.prototype, "scrollIntoView").mockImplementation(() => undefined);
  api.mockImplementation(async () => answer({ ...sample }));
});
afterEach(async () => {
  await setupLocale("zh");
  sessionStorage.clear();
  api.mockReset();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it("requires a deliberate open and keeps the invitation out of the media URL", async () => {
  const w = mount(ReviewPage, { props: { id, inviteKey: key } });
  expect(api).not.toHaveBeenCalled();
  expect(w.find("video").exists()).toBe(false);
  await w.get(".intro button").trigger("click");
  await flushPromises();
  expect(api.mock.calls[0][0]).toBe("/api/v1/review/" + id + "/open");
  expect(api.mock.calls[0][1].headers).toEqual({ "X-Review": "1", "X-Review-Invite": key });
  expect(w.get("video").attributes("src")).toBe("/api/v1/review/" + id + "/media/final");
  expect(w.html()).not.toContain(key);
  w.unmount();
});

it("keeps notes per invitation across refresh, edits times and reuses the lost receipt id", async () => {
  let w = view();
  await flushPromises();
  w.get("video").element.currentTime = 17.2;
  await w.get(".playbar button").trigger("click");
  await w.get("textarea").setValue("字幕");
  await w.get("form").trigger("submit");
  await w.get(".notes .row button").trigger("click");
  await w.get("textarea").setValue("整片节奏");
  await w.get("form").trigger("submit");
  w.unmount();
  const other = view("2".repeat(32));
  await flushPromises();
  expect(other.findAll("article")).toHaveLength(0);
  other.unmount();
  w = view();
  await flushPromises();
  expect(w.findAll("article")).toHaveLength(2);
  await w.get(".actions button").trigger("click");
  await w.findAll("input")[1].setValue("17.1");
  expect(w.get("form button.primary").attributes("disabled")).toBeDefined();
  await w.findAll("input")[1].setValue("19.2");
  await w.get("form").trigger("submit");
  api.mockRejectedValueOnce(new Error("timeout"));
  await w.get("footer button").trigger("click");
  await flushPromises();
  const payload = api.mock.calls.at(-1)![1].body;
  const { request_id, comments } = JSON.parse(payload);
  expect(comments.map((n: { start_ms: number; end_ms: number }) => [n.start_ms,n.end_ms]))
    .toEqual([[17200,19200],[null,null]]);
  expect(w.find(".actions").exists()).toBe(false);
  api.mockResolvedValueOnce(answer({ request_id, count: 2 }));
  await w.get("footer button").trigger("click");
  await flushPromises();
  expect(api.mock.calls.at(-1)![1].body).toBe(payload);
  expect(w.text()).toContain("已收到 2 条修改意见");
  expect(sessionStorage.getItem("review:" + id)).toBeNull();
  w.unmount();
});

it("denies expired sessions without a media request or workbench login redirect", async () => {
  api.mockResolvedValueOnce(answer({}, 404));
  const w = view();
  await flushPromises();
  expect(w.text()).toContain("暂时无法审片");
  expect(w.find("video").exists()).toBe(false);
  expect(w.find("form").exists()).toBe(false);
  w.unmount();
});

it.each([
  ["en", "Comment here", "Subtitles", "We received 1 comment"],
  ["ru", "Отметить", "Субтитры", "Получено 1 замечание"],
] as const)("localizes %s review while preserving the original draft and category", async (lang, mark, category, receipt) => {
  const w = view();
  await flushPromises();
  w.get("video").element.currentTime = 17.2;
  await w.get(".playbar button").trigger("click");
  await w.get("select").setValue("字幕");
  await w.get("textarea").setValue("字幕");
  await w.get("form").trigger("submit");
  w.unmount();

  await setupLocale(lang);
  const localized = view();
  await flushPromises();
  expect(localized.get(".playbar button").text()).toContain(mark);
  expect(localized.get("article small").text()).toBe(category);
  expect(localized.get("article p").text()).toBe("字幕");
  api.mockImplementationOnce(async (_, options) => {
    const { request_id } = JSON.parse(options.body);
    return answer({ request_id, count: 1 });
  });
  await localized.get("footer button").trigger("click");
  await flushPromises();
  expect(JSON.parse(api.mock.calls.at(-1)![1].body).comments).toEqual([
    { category: "字幕", text: "字幕", start_ms: 17200, end_ms: null },
  ]);
  expect(localized.get(".done h2").text()).toBe(receipt);
  localized.unmount();
});

const revision = () => ({ ...sample, version: 9, previous: {
  version: 8, duration_ms: 30000, comments: [
    { text: "白字描边", category: "字幕", status: "done", start_ms: 17200, end_ms: null },
  ],
} });

it.each([
  ["en", "Original V8", "Revised V9", "Resolved", "Changes confirmed for V9"],
  ["ru", "Было · V8", "Стало · V9", "Готово", "Правки в V9 подтверждены"],
] as const)("compares at the previous note and retries a lost %s confirmation without submitting edits", async (lang, old, next, status, done) => {
  await setupLocale(lang);
  api.mockResolvedValueOnce(answer(revision()));
  const w = view();
  await flushPromises();
  expect(w.findAll(".compare button").map(b => b.text())).toEqual([old, next]);
  expect(w.get(".history").text()).toContain(status);
  expect(w.get(".history").text()).toContain("白字描边");
  await w.get(".history button").trigger("click");
  expect(w.get("video").attributes("src")).toBe("/api/v1/review/" + id + "/media/previous");
  await w.get("video").trigger("loadedmetadata");
  expect(w.get("video").element.currentTime).toBe(17.2);
  expect(w.find('[data-testid="review-confirm"]').exists()).toBe(false);
  await w.findAll(".compare button")[1].trigger("click");
  await w.get("video").trigger("loadedmetadata");
  expect(w.get("video").element.currentTime).toBe(17.2);
  await w.get('[data-testid="review-confirm"]').trigger("click");
  expect(api).toHaveBeenCalledTimes(1);
  api.mockRejectedValueOnce(new Error("timeout"));
  await w.get('[data-testid="confirm-result"]').trigger("click");
  await flushPromises();
  const [path, options] = api.mock.calls.at(-1)!;
  expect(path).toBe("/api/v1/review/" + id + "/confirm");
  const body = JSON.parse(options.body);
  expect(body).toEqual({ version: 9, previous_version: 8, request_id: expect.any(String) });
  api.mockResolvedValueOnce(answer({ ...body, confirmed_at: "2026-12-29T00:02:00Z" }));
  await w.get('[data-testid="confirm-result"]').trigger("click");
  await flushPromises();
  expect(api.mock.calls.at(-1)![1].body).toBe(options.body);
  expect(w.get(".done h2").text()).toBe(done);
  expect(w.find("footer").exists()).toBe(false);
  expect(sessionStorage.getItem("review:" + id)).toBeNull();
  w.unmount();
});

it("submits further changes on the revised film without also confirming it", async () => {
  api.mockResolvedValueOnce(answer(revision()));
  const w = view();
  await flushPromises();
  w.get("video").element.currentTime = 23.9;
  await w.get(".playbar button").trigger("click");
  await w.get("textarea").setValue("调整转场");
  await w.get("form").trigger("submit");
  expect(w.find(".decision").exists()).toBe(false);
  api.mockImplementationOnce(async (_, options) => answer({ request_id: JSON.parse(options.body).request_id, count: 1 }));
  await w.get("footer button").trigger("click");
  await flushPromises();
  const [path, options] = api.mock.calls.at(-1)!;
  expect(path).toBe("/api/v1/review/" + id + "/feedback");
  expect(JSON.parse(options.body).comments[0].start_ms).toBe(23900);
  expect(w.get(".done h2").text()).toBe("已收到 1 条修改意见");
  w.unmount();
});

it.each([
  ["zh", "通过 V8 交付包终审", "已通过终审"],
  ["en", "Give final approval for package V8", "Final approval recorded"],
  ["ru", "Согласовать комплект V8", "Окончательно согласовано"],
] as const)("separates final approval from feedback and downloads in %s", async (lang, label, approved) => {
  await setupLocale(lang);
  const packet = { digest:"b".repeat(64), manifest:{ version:8, product:"咖啡", channel:"抖音", price:"",
    content:{title:"咖啡", topics:["新品"], caption:"本机测试", disclosure:"AI",checklist:"check"},
    files:{"film.mp4":"a".repeat(64)} } };
  api.mockResolvedValueOnce(answer({...sample, package:packet, covers:{}}));
  const w=view();
  await flushPromises();
  const button='[data-testid="approve-package"]';
  expect(w.get(button).text()).toBe(label);
  expect(w.get(button).attributes("disabled")).toBeDefined();
  await w.get(".playbar button").trigger("click");
  expect(w.find(button).exists()).toBe(false);
  await w.get("form button").trigger("click");
  await w.get('[data-testid="approval-code"]').setValue("a".repeat(32));
  api.mockRejectedValueOnce(new Error("lost reply"));
  await w.get(button).trigger("click");
  await flushPromises();
  const [path, request]=api.mock.calls.at(-1)!;
  expect(path).toBe("/api/v1/review/"+id+"/approve");
  const body=JSON.parse(request.body);
  expect(body.digest).toBe(packet.digest);
  expect(JSON.stringify(sessionStorage)).not.toContain(body.code);
  api.mockResolvedValueOnce(answer({request_id:body.request_id,package:{...packet,approved_at:"2026-10-01T00:00:00Z"}}));
  await w.get(button).trigger("click");
  await flushPromises();
  expect(api.mock.calls.at(-1)![1].body).toBe(request.body);
  expect(w.text()).toContain(approved);
  expect(w.find('[data-testid="pickup"]').exists()).toBe(false);
  expect(w.find("footer").exists()).toBe(false);
  w.unmount();
  api.mockResolvedValueOnce(answer({...sample, submitted:true, covers:{},
    package:{...packet,approved_at:"2026-10-01T00:00:00Z",allowed:true}}));
  const released = view();
  await flushPromises();
  expect(released.find('[data-testid="pickup"]').exists()).toBe(true);
  const status = released.get(".notes > small").text();
  expect(status).not.toMatch(/仅供审看|For review only|Только для просмотра/);
  released.unmount();
});
