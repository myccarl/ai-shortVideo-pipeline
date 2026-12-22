import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import SceneStudio from "@/components/canvas2/SceneStudio.vue";
import { demoSnapshot } from "@/components/canvas2/sceneStudio";
import type { WebProjectDetail } from "@/types/web";
const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("@/api/client", () => ({ default: { get, post } }));
const project = {
  id: "p",
  shots: [
    { clip_no: 1, scene_summary: "蓝色手冲杯", duration_sec: 4 },
    { clip_no: 2, scene_summary: "注水", duration_sec: 4 },
  ],
} as WebProjectDetail;
const a = { id: "A", name: "方案甲", chosen: true, head: 3, meta_version: 1, baseline: true };
const b = { id: "B", name: "方案乙", head: 2, meta_version: 0 };
const page = (demo = false) => mount(SceneStudio, { props: { project, demo } });
async function open() {
  const w = page();
  await flushPromises();
  return w;
}
type Wrapper = ReturnType<typeof page>;
async function click(w: Wrapper, name: string) {
  const button = w.findAll("button").find((e) => e.text().includes(name));
  expect(button, name).toBeDefined();
  await button!.trigger("click");
  await flushPromises();
}
beforeEach(() => {
  sessionStorage.clear();
  get.mockReset().mockImplementation(async (path: string) => {
    if (path.endsWith("projects/p/studio")) return { data: { branches: [a, b], history: [] } };
    const s = path.includes("/B/") ? b : a;
    return {
      data: { ...demoSnapshot(project), branch_id: s.id, revision: s.head, prices: { "1": { per_shot: 2.67 } } },
    };
  });
  post.mockReset().mockResolvedValue({ data: {} });
});
describe("分支工作区", () => {
  it("keeps demo mode local and read only", async () => {
    const w = page(true);
    await flushPromises();
    expect(w.text()).toContain("只读演示");
    await click(w, "蓝色手冲杯");
    expect(w.find("textarea").attributes("disabled")).toBeDefined();
    expect(w.text()).not.toContain("保存镜头");
    expect(get).not.toHaveBeenCalled();
    expect(post).not.toHaveBeenCalled();
    w.unmount();
  });
  it("audits tab selection and restores it after reopening without changing the default", async () => {
    let w = await open();
    await click(w, "切换到 方案乙");
    expect(post.mock.calls[0][1]).toMatchObject({ action: "switch", revision: 2, meta_version: 0 });
    w.unmount();
    w = await open();
    expect(w.text()).toContain("方案乙 · 分支");
    expect(post).toHaveBeenCalledTimes(1);
    expect(get.mock.calls.at(-1)?.[0]).toContain("/B/studio");
    w.unmount();
  });
  it("creates a branch from a specific revision without buying", async () => {
    const w = await open();
    await click(w, "新建分支");
    await w.get("input[type=number]").setValue(1);
    await w.get("input[maxlength]").setValue("新方案");
    post.mockResolvedValueOnce({ data: { branch_id: "B" } });
    await click(w, "创建并打开");
    expect(post).toHaveBeenCalledTimes(1);
    expect(post.mock.calls[0][1]).toMatchObject({ parent_id: "A", revision: 1, name: "新方案" });
    w.unmount();
  });
  it("requires preview then confirmation, sends the original request and preview hash", async () => {
    const w = await open();
    await w.get(".plus").trigger("click");
    expect(w.text()).not.toContain("添加整场方案");
    post.mockResolvedValueOnce({ data: { previous: {}, affected: ["shot:1", "final"], preview_hash: "H" } });
    await click(w, "添加逐镜方案");
    expect(post.mock.calls[0][0]).toContain("/studio/preview");
    expect(w.text()).toContain("影响范围 · 镜 1、成片");
    expect(post).toHaveBeenCalledTimes(1);
    await click(w, "确认变更");
    expect(post.mock.calls[1][1]).toEqual({ ...post.mock.calls[0][1], preview_hash: "H" });
    w.unmount();
  });
  it("supports escape and keyboard navigation", async () => {
    const w = await open();
    await w.trigger("keydown", { key: "Escape" });
    expect(w.find("aside").exists()).toBe(false);
    await w.trigger("keydown", { key: "ArrowDown" });
    expect(w.get(".picked").text()).toContain("注水");
    await w.trigger("keydown", { key: "Escape" });
    expect(w.emitted("close")).toHaveLength(1);
    w.unmount();
  });
  it("refreshes snapshots on reconnect and ignores events from another tab's branch", async () => {
    const w = await open();
    const count = get.mock.calls.length;
    await w.setProps({
      event: {
        type: "scene_order",
        project_id: "p",
        id: 6,
        created_at: "",
        payload: { branch_id: "B", revision: 2, task_id: "late", sequence: 10 },
      },
    });
    expect(get).toHaveBeenCalledTimes(count);
    await w.setProps({ connection: "reconnecting" });
    await w.setProps({ connection: "open" });
    await flushPromises();
    expect(get.mock.calls.length).toBeGreaterThan(count);
    w.unmount();
  });
});
