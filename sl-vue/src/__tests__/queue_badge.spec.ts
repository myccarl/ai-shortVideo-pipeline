import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";
import ProjectStatusBadge from "@/components/workbench/ProjectStatusBadge.vue";
import { queueLabel } from "@/types/web";

describe("generation queue display", () => {
  it("labels a waiting run with how many are ahead", () => {
    expect(queueLabel({ state: "waiting", ahead: 2, running: 2, capacity: 2 })).toBe("排队中 · 前面 2 个");
    expect(queueLabel({ state: "waiting", ahead: 0, running: 2, capacity: 2 })).toBe("排队中 · 下一个就是你");
    expect(queueLabel({ state: "running", ahead: 0, running: 1, capacity: 2 })).toBe("");
    expect(queueLabel(null)).toBe("");
  });

  it("shows the queue on the project badge only while waiting", () => {
    const waiting = mount(ProjectStatusBadge, {
      props: { status: "generating", queue: { state: "waiting", ahead: 1, running: 2, capacity: 2 } },
    });
    expect(waiting.text()).toContain("排队中 · 前面 1 个");
    expect(waiting.attributes("data-queued")).toBe("true");

    const running = mount(ProjectStatusBadge, {
      props: { status: "generating", queue: { state: "running", ahead: 0, running: 1, capacity: 2 } },
    });
    expect(running.text()).not.toContain("排队");
  });
});
