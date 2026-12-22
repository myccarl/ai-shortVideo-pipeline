import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import SceneArrangement from "@/components/canvas2/SceneArrangement.vue";

const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("@/api/client", () => ({ default: { get, post } }));

const root = "/api/v1/web/projects/p/branches";
const baseline = {
  branch_id: "b", name: "基线", revision: 1, can_undo: false, errors: [], planned: {},
  shots: { a: { clip_no: 1, seconds: 4, visual: "杯子" }, b: { clip_no: 2, seconds: 4, visual: "注水" } },
  scenes: [
    { id: "s1", name: "第一场", members: ["a"], merge_hint: { suggested: false, reasons: ["地点缺失"] } },
    { id: "s2", name: "第二场", members: ["b"] },
  ],
};

async function open() {
  const wrapper = mount(SceneArrangement, { props: { projectId: "p" } });
  expect(get).not.toHaveBeenCalled();
  await wrapper.get("button").trigger("click");
  await flushPromises();
  expect(get).toHaveBeenCalledWith(root);
  expect(post).not.toHaveBeenCalled();
  return wrapper;
}

describe("场景编排", () => {
  beforeEach(() => {
    get.mockReset();
    post.mockReset();
  });

  it("leaves old projects without snapshots read only", async () => {
    get.mockResolvedValueOnce({ data: { branches: [], has_snapshot: false } });
    const w = await open();
    expect(w.text()).toContain("缺少逐镜快照");
    expect(w.text()).not.toContain("建立基线");
  });

  it("requires explicit import and confirmation for conflicting scenes", async () => {
    get.mockResolvedValueOnce({ data: { branches: [], has_snapshot: true } });
    const w = await open();
    post.mockResolvedValueOnce({ data: baseline });
    const click = async (name: string) => {
      await w.findAll("button").find(b => b.text() === name)!.trigger("click");
      await flushPromises();
    };
    await click("从当前项目建立基线");
    expect(post.mock.calls[0][0]).toBe(root);
    await click("合并下一场");
    expect(w.text()).toContain("地点缺失");
    expect(post).toHaveBeenCalledTimes(1);
    post.mockResolvedValueOnce({ data: { ...baseline, revision: 2, can_undo: true,
      scenes: [{ id: "s1", name: "第一场", members: ["a", "b"] }] } });
    await click("确认合并");
    expect(post.mock.calls[1][1]).toMatchObject({ revision: 1, action: "merge", confirm: true, source_id: "s2" });
    expect(w.text()).toContain("8 秒");
    expect(w.text()).toContain("从此镜拆场");
    post.mockResolvedValueOnce({ data: { ...baseline, revision: 3 } });
    await click("撤销上一步");
    expect(post.mock.calls[2][1]).toMatchObject({ revision: 2, action: "undo" });
    expect(w.text()).toContain("修订 3 · 2 场");
  });

  it("resumes the existing baseline and exposes missing files without creating anything", async () => {
    get.mockResolvedValueOnce({ data: { branches: [{ id: "b", baseline: true }] } });
    get.mockResolvedValueOnce({ data: { ...baseline, errors: [{ code: "missing_video" }] } });
    const w = await open();
    expect(get).toHaveBeenLastCalledWith(root + "/b/graph");
    expect(w.text()).toContain("镜头视频不可用");
    expect(w.text()).not.toContain("建立基线");
  });
});
