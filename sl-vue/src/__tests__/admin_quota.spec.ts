import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import client from "@/api/client";
import AdminView from "@/views/AdminView.vue";

const adapter = client.defaults.adapter;
let holdFirstPatch: Promise<void> | undefined;
let timeoutFirst: boolean;
let saved: number | null;
let conflicts: number;
const writes: { method: string; data: { monthly_budget_cny: number | null; budget_version: number } }[] = [];

beforeEach(() => {
  setActivePinia(createPinia());
  writes.length = 0;
  saved = 3.69;
  timeoutFirst = false;
  conflicts = 0;
  let version = 0;
  // Observe the actual JSON after Axios transforms have run.
  client.defaults.adapter = async (config) => {
    if (config.method === "patch" || config.method === "post") {
      const data = JSON.parse(config.data);
      writes.push({ method: config.method, data });
      const apply = () => {
        if (config.method === "patch" && data.budget_version !== version) {
          conflicts++;
          return false;
        }
        saved = data.monthly_budget_cny;
        version++;
        return true;
      };
      if (writes.length === 1 && holdFirstPatch) {
        if (timeoutFirst) {
          void holdFirstPatch.then(apply); // Server may still finish after the client gives up.
          throw new Error("timeout");
        }
        await holdFirstPatch;
      }
      if (!apply()) {
        throw { isAxiosError: true, response: { status: 409, data: { detail: "额度冲突" } } };
      }
    }
    const workspace = { id: "default", name: "测试", monthly_budget_cny: saved, budget_version: version, is_default: true, members: 1 };
    const data = config.method === "patch" ? workspace : config.url?.endsWith("workspaces")
      ? { id: "second", workspaces: [workspace] } : { users: [] };
    return { config, data, status: 200, statusText: "OK", headers: {} };
  };
});

afterEach(() => {
  holdFirstPatch = undefined;
  client.defaults.adapter = adapter;
});

describe("workspace monthly limit", () => {
  it.each([
    ["", "3.69", null, 3.69],
    ["7.40", "", 7.4, null],
  ] as const)("serializes a delayed %s save before Enter submits %s", async (first, last, initial, final) => {
    let release!: () => void;
    holdFirstPatch = new Promise<void>((resolve) => { release = resolve; });
    const w = mount(AdminView);
    await flushPromises();
    const input = w.get('[data-testid="budget-default"]');
    const save = w.findAll("button").find((button) => button.text() === "保存")!;
    await input.setValue(first);
    await save.trigger("click");
    await flushPromises();
    expect(save.attributes("disabled")).toBeDefined();
    for (const next of ["5", last, last]) {
      await input.setValue(next);
      await input.trigger("keyup.enter");
    }
    await flushPromises();
    expect(writes.map((entry) => entry.data.monthly_budget_cny)).toEqual([initial]);
    release();
    await flushPromises();
    expect(writes.map((entry) => entry.data.monthly_budget_cny)).toEqual([initial, final]);
    expect(writes.map((entry) => entry.data.budget_version)).toEqual([0, 1]);
    expect((input.element as HTMLInputElement).value).toBe(last);
    expect(save.attributes("disabled")).toBeUndefined();
    w.unmount();
  });

  it.each(["reopen", "timeout", "second tab"])("rejects a late clear after a new limit (%s)", async (scenario) => {
    let release!: () => void;
    holdFirstPatch = new Promise<void>((resolve) => { release = resolve; });
    timeoutFirst = scenario === "timeout";
    const old = mount(AdminView);
    await flushPromises();
    const input = old.get('[data-testid="budget-default"]');
    await input.setValue("");
    await input.trigger("keyup.enter");
    await flushPromises();
    if (scenario === "reopen") old.unmount();
    if (scenario === "second tab") {
      await input.setValue("9");
      await input.trigger("keyup.enter");
    }
    const current = timeoutFirst ? old : mount(AdminView);
    await flushPromises();
    const fresh = current.get('[data-testid="budget-default"]');
    await fresh.setValue("3.69");
    await fresh.trigger("keyup.enter");
    await flushPromises();
    expect(current.get('[data-testid="admin-notice"]').text()).toContain("已保存");
    release();
    await flushPromises();
    expect(writes.map((e) => e.data)).toEqual([
      { monthly_budget_cny: null, budget_version: 0 },
      { monthly_budget_cny: 3.69, budget_version: 0 },
    ]);
    expect(conflicts).toBe(1);
    expect(saved).toBe(3.69);
    if (scenario === "second tab") {
      expect(old.get('[data-testid="admin-error"]').text()).toContain("额度冲突");
      expect((input.element as HTMLInputElement).value).toBe("3.69");
      old.unmount();
    }
    current.unmount();
  });

  it.each(["3,69", "1,000", "NaN", "1e400", "-1", "3.699", "3.694", "3.69999999999999999", "1000000.01", "0x10"])(
    "prevents nonempty %s from clearing or raising an existing limit or creating an uncapped workspace",
    async (value) => {
      const w = mount(AdminView);
      await flushPromises();
      const input = w.get('[data-testid="budget-default"]');
      await input.setValue(value);
      await input.trigger("keyup.enter");
      await flushPromises();
      expect(writes).toHaveLength(0);
      expect(w.get('[data-testid="admin-error"]').text()).toContain("额度");
      expect(w.find('[data-testid="admin-notice"]').exists()).toBe(false);
      expect((input.element as HTMLInputElement).value).toBe(value);
      await w.get('[data-testid="ws-name"]').setValue("客户 B");
      await w.get('[data-testid="ws-budget"]').setValue(value);
      await w.get("form").trigger("submit");
      await flushPromises();
      expect(writes).toHaveLength(0);
      expect(w.get('[data-testid="admin-error"]').text()).toContain("额度");
      await input.setValue("3.70");
      await input.trigger("keyup.enter");
      await flushPromises();
      expect(writes).toEqual([{ method: "patch", data: { monthly_budget_cny: 3.7, budget_version: 0 } }]);
      expect(w.find('[data-testid="admin-error"]').exists()).toBe(false);
      w.unmount();
    },
  );

  it.each([["0", 0], [" 3.69 ", 3.69], ["1000000.00", 1000000], ["", null]] as const)(
    "maps %s to an explicit amount or a deliberate clear",
    async (raw, expected) => {
      const w = mount(AdminView);
      await flushPromises();
      const input = w.get('[data-testid="budget-default"]');
      await input.setValue(raw);
      await input.trigger("keyup.enter");
      await flushPromises();
      expect(writes).toEqual([{ method: "patch", data: { monthly_budget_cny: expected, budget_version: 0 } }]);
      expect(w.get('[data-testid="admin-notice"]').text()).toContain("已保存");
      w.unmount();
    },
  );
});
