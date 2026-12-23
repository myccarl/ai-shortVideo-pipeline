import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, expect, it, vi } from "vitest";
import ExperimentPublish from "@/components/canvas2/ExperimentPublish.vue";

const api = vi.hoisted(() => ({get:vi.fn(), post:vi.fn()}));
vi.mock("@/api/client", () => ({default:api}));
vi.mock("@/api/webApi", () => ({extractApiError:() => "授权缺失"}));

beforeEach(() => {
  api.post.mockReset();
  api.get.mockReset().mockImplementation(async (url:string) => {
    if (url.endsWith("/publications")) return {data:{publications:[],history:[]}};
    if (url.includes("/variants/")) {
      const label = url.split("/").at(-2);
      if (label === "C") throw new Error();
      return {data:{label, code:"ABCD1234EF56", simulated:true, branch_id:label, revision:2, suggested_title:"蓝杯"}};
    }
    return {data:{variants:[..."RABC"].map(label=>({label,id:label})), platform:"douyin", account:"offline"}};
  });
});

async function open() {
  const w = mount(ExperimentPublish, {props:{projectId:"project",experimentId:"exp"},
    global:{stubs:{SceneCompare:true}}});
  expect(api.get).not.toHaveBeenCalled();
  await w.get('[data-testid="delivery-open"]').trigger("click");
  await flushPromises();
  return w;
}

it("isolates a failed variant and opens 5e with exact delivered revisions, no publication", async () => {
  const w = await open();
  expect(w.text()).toContain("授权缺失");
  expect(w.findAll('[data-testid^="register-"]')).toHaveLength(3);
  await w.get(".pair button").trigger("click");
  expect(w.getComponent({name:"SceneCompare"}).props("branches")).toMatchObject([{id:"R",head:2},{id:"B",head:2}]);
  expect(api.post).not.toHaveBeenCalled();
});

it("only submits a manual registration, preserving item text and the selected delivery code", async () => {
  const w = await open();
  await w.get('[data-testid="register-B"]').trigger("click");
  expect(w.text()).toContain("模拟登记");
  expect(api.post).not.toHaveBeenCalled();
  await w.findAll("form input")[1].setValue("000012345678901234567");
  await w.get("form").trigger("submit");
  await flushPromises();
  expect(w.find("form").exists()).toBe(false);
  expect(api.post).toHaveBeenCalledWith(expect.stringContaining("/exp/publications"),
    expect.objectContaining({item_id:"000012345678901234567",label:"B",delivery_code:"ABCD1234EF56"}));
});
