import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import * as api from "@/api/effectsApi";
import SnapTrip from "@/components/effects/SnapTrip.vue";
import { setupLocale, txServer } from "@/i18n";

vi.mock("@/api/effectsApi");
const data: api.StoryCatalog = {
  jobs: [], scenes: [["房间",0,4500,"开场"]], indices: [0],
  defaults: [{ en:"Hello.", ru:"Привет.", zh:"你好。", start:200, end:1500, advance:0 }],
};
beforeEach(() => {
  setActivePinia(createPinia());
  vi.resetAllMocks();
});

it("查看、取消、改选试片均不会购买，只有确认授权后才提交", async () => {
  const s = {
    id:"st_test", revision:7, status:"已确认", source:"", cover:"", spent:0, lines:data.defaults,
    refs:["one"], approved:true, mode:"both", voice:"en", running:false, versions:[], trial:["Hello."],
    plans:{
      trial:{available:true,total:7.2,rows:[{unit:"trial",label:"12 秒试片",cny:7.2}]},
      full:{available:true,total:18,rows:[]},
    },
  } as unknown as api.Story;
  vi.mocked(api.getStory).mockResolvedValue(s);
  vi.mocked(api.runStory).mockResolvedValue(s);
  const w = mount(SnapTrip, {props:{id:s.id,data}});
  await flushPromises();
  const press = (text:string) => w.findAll("button").find(b=>b.text().includes(text))!.trigger("click");
  await press("确认生成");
  await press("12 秒试片");
  await press("核对并生成");
  expect(w.get("dialog .primary").attributes("disabled")).toBeDefined();
  await press("取消");
  await press("核对并生成");
  expect(api.runStory).not.toHaveBeenCalled();
  await w.get("dialog input").setValue(true);
  await w.get("dialog .primary").trigger("click");
  expect(api.runStory).toHaveBeenCalledTimes(1);
  expect(api.runStory).toHaveBeenCalledWith(expect.objectContaining({revision:7}), "trial", true);
  w.unmount();
});

afterEach(() => setupLocale("zh"));
it.each(["en","ru"] as const)("localises all story stages and receipts without changing the script (%s)", async (lang) => {
  await setupLocale(lang);
  const catalog: api.StoryCatalog = {...data, scenes:[["房间",0,4500,"先想想晚饭，打响指。"]]};
  const title = lang==="ru" ? "Путешествие по щелчку" : "Travel in a Snap";
  const noZh = (value:string) => expect(value).not.toMatch(/[\u4e00-\u9fff]/);
  const intro = mount(SnapTrip, {props:{id:"",data:catalog}});
  expect(intro.text()).toContain(title);
  noZh(intro.text());
  intro.unmount();
  const s = {
    id:"st_test", revision:1, status:"已导入 · 可编辑", source:"", cover:"", spent:0, lines:data.defaults,
    refs:["one"], approved:true, mode:"both", voice:"en", running:false, trial:["Hello."], warnings:["第 1 句未能稳定识别嘴唇，请检查遮挡。"],
    versions:[{kind:"full",video:"v",srt:"sub",mode:"both",voice:"en",warnings:[]},{kind:"trial",video:"t",srt:"",mode:"off",voice:"en",warnings:[]}],
    plans:{
      portrait:{available:true,total:0.4,rows:[{unit:"ref0",label:"房间定妆图",cny:0.4}]},
      trial:{available:true,total:7.2,rows:[{unit:"trial",label:"12 秒试片",cny:7.2}]},
      full:{available:true,total:0,rows:[]},
      redoB:{available:true,total:11.4,rows:[{unit:"B",label:"后段 19 秒",cny:11.4}]}
    },
  } as unknown as api.Story;
  vi.mocked(api.getStory).mockResolvedValue(s);
  const w = mount(SnapTrip, {props:{id:s.id,data:catalog}});
  await flushPromises();
  noZh(w.text());
  for (const n of [0,1,2]) {
    await w.findAll("nav button")[n].trigger("click");
    await flushPromises();
    if(n===1) {
      const content=w.get(".line label:last-child input").element as HTMLInputElement;
      expect(content.value).toBe("你好。");
      expect(w.get(".subs").text()).toBe("Hello.你好。");
      noZh(w.get("fieldset section").text());
    } else noZh(w.text());
  }
  await w.get("button.option").trigger("click");
  await w.get("fieldset button.primary").trigger("click");
  noZh(w.text());
  expect(w.get("dialog").text()).toContain("¥7.20");
  expect(w.get("dialog input").element).toBeDefined();
  expect(api.runStory).not.toHaveBeenCalled();
  for (const status of ["正在生成 · 江边火锅定妆图","逐句检查对白与嘴唇 · 后段 19 秒","前段 11 秒已完成","第 3 句请用简短英文，建议不超过 5 个词"]) noZh(txServer(status));
  w.unmount();
});

it("切换口播和字幕只更新分镜，不自动购买生成服务", async () => {
  const story = {
    id:"st_voices", revision:4, status:"已确认", spent:0, lines:data.defaults.map(l=>({...l})),
    refs:["one"], approved:true, mode:"both", voice:"en", running:false, versions:[], plans:{}
  } as unknown as api.Story;
  vi.mocked(api.getStory).mockResolvedValue(story);
  const w=mount(SnapTrip, {props:{id:story.id, data}});
  await flushPromises();
  await w.get('[data-testid="voice"]').setValue("ru");
  await w.get('[data-testid="subtitles"]').setValue("en");
  expect(w.get(".subs").text()).toBe("Hello.");
  expect(w.findAll(".line input").map(x=>(x.element as HTMLInputElement).value)).toEqual(["Привет.","Hello."]);
  await w.get('[data-testid="subtitles"]').setValue("ru_en");
  expect(w.get(".subs").text()).toBe("Привет.Hello.");
  expect(w.findAll(".line input")).toHaveLength(2);
  await w.get('[data-testid="subtitles"]').setValue("off");
  expect(w.find(".subs").exists()).toBe(false);
  expect(w.findAll(".line input")).toHaveLength(1);
  vi.mocked(api.editStory).mockImplementation(async edited=>({...edited,revision:5}));
  await w.get(".summary .link").trigger("click");
  await flushPromises();
  expect(api.editStory).toHaveBeenCalledWith(expect.objectContaining({voice:"ru",mode:"off"}));
  expect(api.runStory).not.toHaveBeenCalled();
  w.unmount();
});
