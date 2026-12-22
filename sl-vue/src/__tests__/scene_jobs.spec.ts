import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import SceneJobs from "@/components/canvas2/SceneJobs.vue";

const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("@/api/client", () => ({ default: { get, post } }));

const root = "/api/v1/web/projects/p/branches/b";
const q = {
  mode: "per_shot", scene_id: "s", scope: "refresh", transition: "cut", revision: 2,
  input_hash: "input", quote_id: "q", version: "offline", affordable: true,
  total_cny: 5, history_cny: 3, reserved_cny: 0, steps: [], breakdown_cny: { video: 5 },
};
const completed = {
  order_id: "one", branch_id: "b", revision: 2, status: "completed", sequence: 3, quote: q, actions: [],
};
async function panel() {
  const w = mount(SceneJobs, {
    props: { projectId: "p", branchId: "b", revision: 2, scenes: [{ id: "s", name: "开头" }] },
  });
  await flushPromises();
  expect(get).toHaveBeenCalledWith(root + "/renders");
  expect(post).not.toHaveBeenCalled();
  const click = async (label: string) => {
    await w.findAll("button").find(b => b.text().startsWith(label))!.trigger("click");
    await flushPromises();
  };
  return { w, click };
}

describe("场景模拟", () => {
  beforeEach(() => {
    get.mockReset().mockResolvedValue({ data: { orders: [] } });
    post.mockReset();
  });
  it("requires explicit confirmation, retains the request key on timeout and never buys both", async () => {
    const { w, click } = await panel();
    post.mockResolvedValueOnce({ data: {
      per_shot: q, whole_scene: { ...q, mode: "whole_scene", affordable: false },
      combined: { total_cny: 10, affordable: false },
    } });
    await click("逐镜与整场报价");
    expect(post).toHaveBeenCalledTimes(1);
    expect(w.text()).toContain("两路合计超预算");
    expect(w.findAll("button").find(b => b.text().includes("余额不足"))!.attributes("disabled")).toBeDefined();
    post.mockRejectedValueOnce(new Error("timeout"));
    await click("确认逐镜");
    post.mockResolvedValueOnce({ data: completed });
    await click("确认逐镜");
    expect(post.mock.calls[1]).toEqual(post.mock.calls[2]);
    expect(post.mock.calls[1]).toEqual([root + "/renders", expect.objectContaining({ maximum_cny: 5, mode: "per_shot", quote_id: "q" })]);
    expect(w.text()).toContain("免费选用");
    post.mockResolvedValueOnce({ data: {} });
    await click("免费选用");
    expect(post).toHaveBeenCalledTimes(4);
    expect(post.mock.calls[3][0]).toBe(root + "/select");
    expect(w.emitted("selected")).toHaveLength(1);
    w.unmount();
  });
  it("invalidates changed quotes and keeps composition separate", async () => {
    const { w, click } = await panel();
    const compose = { ...q, mode: "compose", scene_id: null };
    post.mockResolvedValue({ data: { compose } });
    await click("当前编排合成报价");
    expect(w.text()).toContain("确认合成");
    await w.get('select[aria-label="场间转场"]').setValue("fade");
    expect(w.text()).not.toContain("确认合成");
    await click("当前编排合成报价");
    post.mockResolvedValueOnce({ data: { ...completed, quote: compose } });
    await click("确认合成");
    expect(post.mock.calls.map(([url]) => url)).toEqual([root + "/compose/quote", root + "/compose/quote", root + "/compose"]);
    w.unmount();
  });
  it("labels media by shot rather than by billing action", async () => {
    get.mockResolvedValueOnce({ data: { orders: [{
      ...completed, actions: [
        { key: "v1", kind: "video", step: 0, media: { asset_id: "1" } },
        { key: "r1", kind: "review", step: 0 },
        { key: "v2", kind: "video", step: 1, media: { asset_id: "2" } },
      ],
    }] } });
    const { w } = await panel();
    expect(w.findAll("a").map(a => a.text())).toEqual(["预览视频 1", "预览视频 2"]);
    w.unmount();
  });
  it("ignores foreign branches and late status responses", async () => {
    get.mockResolvedValueOnce({ data: { orders: [completed, { ...completed, branch_id: "x", order_id: "foreign" }] } });
    const { w, click } = await panel();
    get.mockResolvedValueOnce({ data: { orders: [{ ...completed, status: "queued", sequence: 1 }] } });
    await click("刷新订单");
    expect(w.text()).toContain("已完成");
    expect(w.text()).not.toContain("foreign");
    expect(w.text()).not.toContain("排队中");
    w.unmount();
  });
});
