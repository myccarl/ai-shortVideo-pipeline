import { mount, flushPromises } from "@vue/test-utils";
import { expect, it, vi } from "vitest";
import ExperimentImport from "@/components/canvas2/ExperimentImport.vue";

const api = vi.hoisted(()=>({get:vi.fn(), post:vi.fn()}));
vi.mock("@/api/client",()=>({default:api}));
vi.mock("@/api/webApi",()=>({extractApiError:()=>"导入失败"}));

it("previews before confirming, requires a reason for an explicit correction", async ()=>{
  const w = mount(ExperimentImport,{props:{root:"/exp",publications:[{
    id:"item",account:"a",platform:"douyin",item_id:"001",status:"bound",manifest:{code:"AAA",label:"B"},
  }]}});
  api.get.mockResolvedValue({data:[]});
  api.post.mockResolvedValueOnce({data:{missing:["likes"], credential:"binding-1",
    rows:[{line:3,state:"conflict",label:"B",platform_item_id:"001",reason:"累计回退"}]}})
    .mockResolvedValueOnce({data:{inserted:1,skipped:0}});
  const file = w.get('input[type=file]');
  Object.defineProperty(file.element,"files",{value:[new File(["作品ID,播放量"],"input.csv")]});
  await file.trigger("change");
  await w.get("input").setValue("2026-10-04T10:00:00+08:00");
  await w.get("button").trigger("click");
  await vi.waitFor(()=>expect(w.text()).toContain("累计回退"));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/exp/imports/preview",expect.objectContaining({account:"a",platform:"douyin"}));
  await w.get("input[type=checkbox]").setValue(true);
  expect(w.findAll("button")[1].attributes("disabled")).toBeDefined();
  await w.get("input[placeholder^='更正']").setValue("更正数据");
  await w.findAll("button")[1].trigger("click");
  await flushPromises();
  expect(api.post).toHaveBeenLastCalledWith("/exp/imports/confirm",expect.objectContaining({
    corrections:[3],credential:"binding-1",reason:"更正数据",
  }));
  expect(w.emitted("changed")).toHaveLength(1);
});

it("does not allow uploads for unbound publications",()=>{
  const w = mount(ExperimentImport,{props:{root:"/exp",publications:[]}});
  expect(w.find("input[type=file]").exists()).toBe(false);
});
