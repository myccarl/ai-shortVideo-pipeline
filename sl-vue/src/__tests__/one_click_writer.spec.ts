import { enableAutoUnmount, flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import client from "@/api/client";
import { setupLocale } from "@/i18n";
import { stories } from "@/components/oneclick/stories";
import OneClickView from "@/views/OneClickView.vue";
import StoryView from "@/views/StoryView.vue";

const push = vi.fn();
vi.mock("vue-router", () => ({
  useRouter: () => ({ push }), onBeforeRouteLeave: vi.fn(), onBeforeRouteUpdate: vi.fn(),
}));
vi.mock("@/api/client", () => ({ default: { get: vi.fn(), post: vi.fn() } }));

const get = vi.mocked(client.get);
const post = vi.mocked(client.post);
const options = { enabled: true, model: "deepseek-v4-pro", reserve_cny: 0.5 };
const id = (name: string) => `[data-testid="${name}"]`;
enableAutoUnmount(afterEach);
beforeEach(() => {
  setActivePinia(createPinia());
  push.mockReset();
  get.mockReset().mockResolvedValue({ data: options });
  post.mockReset();
});
afterEach(() => setupLocale("zh"));

it.each(["zh", "en", "ru"] as const)("requires one explicit confirmation in %s, even for a built-in topic", async locale => {
  await setupLocale(locale);
  const page = mount(OneClickView, { global: { stubs: { FilmCurtain: true } } });
  await flushPromises();
  await page.get(id("story-duration")).setValue("45");
  await page.get(id("story-write")).trigger("click");
  const dialog = page.get("dialog");
  expect(dialog.attributes("open")).toBeDefined();
  expect(dialog.text()).toContain("¥0.50");
  expect(dialog.text()).toContain("DeepSeek V4 Pro");
  if (locale !== "zh") expect(dialog.text()).not.toMatch(/\p{Script=Han}/u);
  if (locale === "ru") expect(page.get(id("writer-confirm")).text()).toContain("оплату");
  await page.get(id("writer-cancel")).trigger("click");
  expect(post).not.toHaveBeenCalled();

  await page.get(id("story-write")).trigger("click");
  post.mockResolvedValue({ data: { id: "P1" } });
  const confirm = page.get(id("writer-confirm"));
  await Promise.all([confirm.trigger("click"), confirm.trigger("click")]);
  await flushPromises();
  expect(post).toHaveBeenCalledTimes(1);
  expect(post).toHaveBeenCalledWith("/api/v1/web/one-click/write", {
    topic: page.get<HTMLTextAreaElement>(id("story-topic")).element.value,
    locale, ratio: "9:16", seconds: 45, confirmed_cny: 0.5, request_id: expect.any(String),
  }, { timeout: 180_000 });
  expect(push).toHaveBeenCalledWith({ name: "one-click-story", params: { id: "P1" } });
});

it("keeps Enter local and never offers the writer for existing or reference scripts", async () => {
  get.mockResolvedValue({ data: { ...options, enabled: false } });
  post.mockResolvedValue({ data: { id: "P1" } });
  const page = mount(OneClickView, { global: { stubs: { FilmCurtain: true } } });
  await flushPromises();
  expect(page.get(id("story-write")).attributes("disabled")).toBeDefined();
  await page.get(id("story-topic")).trigger("keydown.enter");
  expect(post).toHaveBeenCalledWith("/api/v1/web/one-click", expect.objectContaining({ mode: "idea" }));
  for (const mode of ["copy", "reference"]) {
    await page.get(id("mode-" + mode)).trigger("click");
    expect(page.find(id("story-write")).exists()).toBe(false);
  }
});

it("keeps the user's idea on a network failure without paying for another request or inserting a sample", async () => {
  post.mockRejectedValue({ isAxiosError: true, code: "ETIMEDOUT" });
  const page = mount(OneClickView, { global: { stubs: { FilmCurtain: true } } });
  await flushPromises();
  await page.get(id("story-topic")).setValue("阿婆搬家");
  await page.get(id("story-write")).trigger("click");
  await page.get(id("writer-confirm")).trigger("click");
  await flushPromises();
  expect(page.get("[role=alert]").text()).toContain("避免重复付费");
  expect(page.get<HTMLTextAreaElement>(id("story-topic")).element.value).toBe("阿婆搬家");
  expect(post).toHaveBeenCalledTimes(1);
  expect(push).not.toHaveBeenCalled();
});

it("uses the saved story language, source and latest version when switching ideas on a sample topic", async () => {
  await setupLocale("ru");
  const draft = { title: "Evening", ratio: "1:1", shots: [{ seconds: 6, text: "One" }, { seconds: 8, text: "Two" }] };
  const project = {
    id: "P", locale: "en", editable: true, mode: "idea", topic: stories[0].topic[1],
    versions: [draft, { ...draft, title: "Edited" }], writing: { "1": { cost_cny: 0.0123 } },
  };
  get.mockResolvedValueOnce({ data: project });
  const page = mount(StoryView, { props: { id: "P" }, global: { stubs: { RouterLink: true } } });
  await flushPromises();
  await page.get(id("story-versions")).setValue("1");
  expect(page.get(id("writer-cost")).text()).toContain("¥0.0123");
  expect(page.get(id("story-script")).findAll("p")).toHaveLength(2);
  await page.get(id("alternative")).trigger("click");
  expect(page.get("dialog").text()).toContain("Английский");
  expect(page.get("dialog").text()).toContain("V1");
  expect(post).not.toHaveBeenCalled();
  post.mockResolvedValue({ data: { ...project, versions: [...project.versions, { ...draft, title: "Night" }] } });
  await page.get(id("writer-confirm")).trigger("click");
  await flushPromises();
  expect(post).toHaveBeenCalledWith("/api/v1/web/one-click/write", {
    project_id: "P", base: 2, source: 1, confirmed_cny: 0.5, request_id: expect.any(String),
  }, { timeout: 180_000 });
  expect(page.get(id("story-title")).text()).toBe("Night");
});
