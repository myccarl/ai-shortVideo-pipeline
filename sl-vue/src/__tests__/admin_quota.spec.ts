import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import client from "@/api/client";
import AdminView from "@/views/AdminView.vue";

const adapter = client.defaults.adapter;
const writes: { method: string; data: { monthly_budget_cny: number | null } }[] = [];

beforeEach(() => {
  setActivePinia(createPinia());
  writes.length = 0;
  let saved: number | null = 3.69;
  // Observe the actual JSON after Axios transforms have run.
  client.defaults.adapter = async (config) => {
    if (config.method === "patch" || config.method === "post") {
      const data = JSON.parse(config.data);
      writes.push({ method: config.method, data });
      saved = data.monthly_budget_cny;
    }
    const data = config.url?.endsWith("workspaces")
      ? { id: "second", workspaces: [{ id: "default", name: "测试", monthly_budget_cny: saved, is_default: true, members: 1 }] }
      : { users: [] };
    return { config, data, status: 200, statusText: "OK", headers: {} };
  };
});

afterEach(() => {
  client.defaults.adapter = adapter;
});

describe("workspace monthly limit", () => {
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
      expect(writes).toEqual([{ method: "patch", data: { monthly_budget_cny: 3.7 } }]);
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
      expect(writes).toEqual([{ method: "patch", data: { monthly_budget_cny: expected } }]);
      expect(w.get('[data-testid="admin-notice"]').text()).toContain("已保存");
      w.unmount();
    },
  );
});
