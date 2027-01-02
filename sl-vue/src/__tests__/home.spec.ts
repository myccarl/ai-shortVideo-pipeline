import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import ProjectListView from "@/views/ProjectListView.vue";

const push = vi.fn();
vi.mock("vue-router", () => ({
  useRouter: () => ({ push }),
  RouterLink: { props: ["to"], template: "<a><slot /></a>" },
}));
vi.mock("@/api/webApi", () => ({
  fetchProjects: vi.fn().mockResolvedValue([]),
  extractApiError: () => "error",
  buildAuthorizedAssetUrl: (url: string) => url,
  fetchCharacterLibrary: vi.fn().mockResolvedValue({
    characters: [
      { key: "a", display_name: "阿宁", usable: true, assets: [{ enabled: true, url: "/a1" }, { enabled: true, url: "/a2" }] },
      { key: "b", display_name: "待授权", usable: false, assets: [{ enabled: true, url: "/b1" }] },
    ],
  }),
}));

describe("首页创作入口", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    push.mockClear();
  });

  it("样片拍同款填入想法，提交时带去新建页", async () => {
    const page = mount(ProjectListView);
    await flushPromises();
    await page.findAll('[data-testid="showcase"] button')[1].trigger("click");
    expect((page.get('[data-testid="home-idea"]').element as HTMLTextAreaElement).value).toBe("一杯手冲咖啡是怎么做出来的");
    await page.get("form").trigger("submit");
    expect(push).toHaveBeenCalledWith({ name: "project-new", query: { theme: "一杯手冲咖啡是怎么做出来的" } });
  });

  it("保留原入口，并把首页想法带入一键成片，不放入地址栏", async () => {
    const page = mount(ProjectListView);
    await flushPromises();
    await page.get('[data-testid="home-idea"]').setValue("在雪里跳舞");
    await page.get('[data-testid="home-one-click"]').trigger("click");
    expect(push).toHaveBeenCalledWith({ name: "one-click", state: { idea: "在雪里跳舞" } });
  });

  it("主角只列可用的，悬停才加载第二张照片，点击带上角色", async () => {
    const page = mount(ProjectListView);
    await flushPromises();
    const cast = page.findAll('[data-testid="character-cast"] button');
    expect(cast).toHaveLength(1);
    expect(cast[0].findAll("img")).toHaveLength(1);
    await cast[0].trigger("pointerenter");
    expect(cast[0].findAll("img").map((i) => i.attributes("src"))).toEqual(["/a1?thumb=1", "/a2?thumb=1"]);
    await cast[0].trigger("click");
    expect(push).toHaveBeenCalledWith({ name: "project-new", query: { character: "a" } });
  });
});
