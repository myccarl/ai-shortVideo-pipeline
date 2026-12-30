import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import LocaleSwitch from "@/components/layout/LocaleSwitch.vue";
import UsageCharges from "@/components/UsageCharges.vue";
import { sceneLabel } from "@/utils/time";
import { setupLocale, tx, txServer } from "@/i18n";
import en from "@/i18n/en";
import ru from "@/i18n/ru";
import server from "@/i18n/server.en";
import serverRu from "@/i18n/server.ru";

const SRC = join(process.cwd(), "src");
function sources(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((f) => {
    const path = join(dir, f.name);
    if (f.isDirectory()) return /^(__tests__|fixtures|i18n|demo)$/.test(f.name) ? [] : sources(path);
    return /\.(vue|ts)$/.test(f.name) ? [path] : [];
  });
}
const slots = (text: string) => [...new Set(text.match(/\{\d+/g) ?? [])].sort().join();

afterEach(() => setupLocale("zh"));

describe("Russian localization", () => {
  it("preserves placeholders in the UI and translated server messages", () => {
    for (const [key, text] of Object.entries(ru)) {
      expect(slots(text), key).toBe(slots(key));
    }
    for (const [key, text] of Object.entries(serverRu)) {
      expect(slots(text), key).toBe(slots(server[key]));
    }
  });

  it("uses Russian plural forms for shots, clips and versions", async () => {
    await setupLocale("ru");
    expect(document.documentElement.lang).toBe("ru");
    expect(tx("{0} 个镜头 · {1}s · 约 ¥{2}", [1, 5, "3.25"])).toBe("1 кадр · 5 с · около ¥3.25");
    expect(tx("{0} 个镜头 · {1}s", [2, 10])).toBe("2 кадра · 10 с");
    expect(tx("{0} 个镜头 · {1}s", [11, 55])).toBe("11 кадров · 55 с");
    expect(tx("{0} 段", [21])).toBe("21 клип");
    expect(tx("镜头 {0} · {1} 个版本", [3, 22])).toBe("Кадр 3 · 22 версии");
    expect(tx("镜头 {0} · {1} 个版本", [3, 14])).toBe("Кадр 3 · 14 версий");
  });

  it("translates storyboard feedback", async () => {
    await setupLocale("ru");
    expect(tx("AI 短视频工作台")).toBe("Видеостудия");
    expect(txServer("准备分镜失败：镜头不存在")).toBe("Не удалось подготовить раскадровку. Кадр не найден");
    expect(txServer("本段成本 ¥3.81 偏高（可灵 pro 模式或重生成多次）")).toContain("Высокая стоимость клипа (¥3.81)");
  });

  it("covers every UI and server key in Russian", () => {
    expect(Object.keys(en).filter(key => !ru[key])).toEqual([]);
    expect(Object.keys(server).filter(key => !serverRu[key])).toEqual([]);
    for (const [key, text] of Object.entries({ ...serverRu, ...ru })) {
      expect(text, key).not.toMatch(/\p{Script=Han}/u);
    }
  });

  it("translates merchant warnings without rewriting unrecognized client text", async () => {
    await setupLocale("ru");
    expect(txServer("指定许可不存在或已撤回")).toBe("Разрешение не найдено или отозвано.");
    expect(txServer("相同精修已保存在 V12，请从工单打开")).toContain("уже сохранены в V12");
    expect(txServer("商品名称有差异，工单「Латте」、简报「Раф」，请核实为同一商品"))
      .toContain("Заказ «Латте», Бриф «Раф»");
    expect(txServer("海边小店「晚安」")).toBe("海边小店「晚安」");
  });

  it("distinguishes estimates, approvals and budget errors", async () => {
    await setupLocale("ru");
    expect(tx("确认生成 · 约 ¥{0}", ["6.67"])).toBe("Подтвердить запуск · около ¥6.67");
    expect(tx("用这版，继续 →")).toBe("Утвердить и продолжить →");
    expect(txServer("准备分镜失败：镜头不存在")).toBe("Не удалось подготовить раскадровку. Кадр не найден");
    expect(txServer("项目可用预算不足（需 ¥6.50，剩 ¥4.00）")).toBe("Бюджета проекта не хватает. Нужно ¥6.50, осталось ¥4.00.");
    expect(txServer("一家开在海边的小店")).toBe("一家开在海边的小店");
  });
});

describe("中文 / English", () => {
  it("has English for every text on the pages", () => {
    const missing: string[] = [];
    for (const file of sources(SRC)) {
      const code = readFileSync(file, "utf8");
      for (const m of code.matchAll(/\btx\(\s*("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')/g)) {
        const raw = m[1];
        const key = (raw[0] === '"' ? JSON.parse(raw) as string : raw.slice(1, -1)).trim();
        if (en[key] === undefined) missing.push(`${file.slice(SRC.length)}: ${key}`);
      }
    }
    expect(missing).toEqual([]);
  });

  it("keeps the same slots and leaves no Chinese or Cyrillic text in English", () => {
    for (const [zh, text] of Object.entries(en)) expect(slots(text), zh).toBe(slots(zh));
    for (const [zh, text] of [...Object.entries(server), ...Object.entries(en)]) {
      // 后端的长提示可以省掉用不上的数，但不能多出没有来源的
      for (const slot of text.match(/\{\d+/g) ?? []) expect(zh).toContain(slot);
      expect(text, zh).not.toMatch(/[\p{Script=Han}\p{Script=Cyrillic}，。；：（）]/u);
    }
  });

  it("labels all three language buttons in English", async () => {
    await setupLocale("en");
    const buttons = mount(LocaleSwitch).findAll("button");
    expect(buttons.map(b => b.text())).toEqual(["Chinese", "English", "Russian"]);
    expect(buttons.map(b => b.attributes("lang"))).toEqual(["en", "en", "en"]);
  });

  it("localizes workbench access, recording and account messages", async () => {
    await setupLocale("en");
    expect(txServer("仅开放工作台接口")).toContain("workbench");
    expect(txServer("本机试样仅供查看分镜与成片，未开放生成和计费操作。")).toContain("billing");
    expect(txServer("密码至少 8 位")).toContain("8 characters");
    expect(txServer("客户名称最多 40 个字")).toBe("Client name can have at most 40 characters");
    expect(txServer("S08 录音须为 48 kHz、16 位单声道或双声道 PCM WAV，时长不能超过本镜")).toMatch(/^S08.*48 kHz.*shot/);
  });

  it("keeps experiment names intact while translating the charge", async () => {
    await setupLocale("en");
    const charge = { kind: "experiment_batch", ref_id: "", status: "settled", kind_label: "实验批量渲染", amount_cny: 0, created_at: "" } as const;
    const w = mount(UsageCharges, { props: { charges: [
      { ...charge, title: "封面 批量渲染" },
      { ...charge, title: "实验批量续办（跨月增量）" },
    ] } });
    expect(w.text()).toContain("封面");
    expect(w.text()).not.toMatch(/批量|跨月/);
  });

  it("localizes imported shot metadata and preserves the original description", async () => {
    await setupLocale("en");
    expect(txServer("可灵 4.0 Flash · 原片3秒 · 实扣1.8点")).toBe("Kling 4.0 Flash · Source 3s · 1.8 credits charged");
    expect(txServer("可灵试用包实扣 1 点，输出 5 秒")).toContain("1 credit charged");
    expect(sceneLabel("店门（1.70 秒）", true)).toBe("店门 (1.70s)");
    expect(txServer("冬日夜跑·快节奏核心拆解")).toBe("冬日夜跑 · Quick breakdown");
  });

  it("translates nested shot changes, batch failures and resumption notices", async () => {
    await setupLocale("en");
    for (const source of [
      "第 1 段已切换到 v2（初版）。第 2 段是接它的结尾画面拍的，可以按新结尾重拍一版接上。成片还是旧的，更新后生效。",
      "变体 A 首帧（xyz）缺失或内容已变化、基准成片 R（004）缺失或内容已变化，请恢复原素材或重新报价确认",
      "作业断点缺少对应预占，请先核对费用",
      "所有视频模型都失败了（Kling）：可灵生成超时（300s） task=ABC",
      "工作区、评审或选择记录已停用",
      "已完成 1/2 项，在「重拍镜头 2」时停止。请检查预算或稍后重试",
    ]) expect(txServer(source), source).not.toMatch(/\p{Script=Han}/u);
  });

  it("translates the completion summary and each fallback, keeping diagnostic codes", async () => {
    await setupLocale("en");
    const result = txServer("视频生成完成（4.0MB，5/5 段成功）。BGM: Blue。\n⚠️ 本次成片有 2 项降级：TTS_FAILED（AI 配音生成失败，成片将无旁白）；COVER_FAILED（封面生成失败）");
    expect(result).toContain("Music: Blue.");
    expect(result).toMatch(/2 fallbacks.*TTS_FAILED.*voice.*COVER_FAILED.*cover/i);
    expect(result).not.toMatch(/[\p{Script=Han}。；]/u);
  });

  it("shows Chinese unchanged by default", () => {
    expect(tx("镜头 {0}", [3])).toBe("镜头 3");
    expect(txServer("镜头不存在")).toBe("镜头不存在");
  });

  it("fills slots, plurals and backend sentences in English", async () => {
    await setupLocale("en");
    expect(tx("{0} 段", [1])).toBe("1 clip");
    expect(tx("{0} 段", [2])).toBe("2 clips");
    expect(txServer("镜头不存在")).toBe("Shot not found");
    expect(txServer("项目 AB12 不存在")).toBe("Project AB12 does not exist");
    expect(txServer("准备分镜失败：镜头不存在")).toBe("Could not prepare the storyboard: Shot not found");
    expect(txServer("【标题】早安\n视频ID：A1")).toBe("Title: 早安\nVideo ID: A1");
    expect(txServer("一家开在海边的小店")).toBe("一家开在海边的小店");
  });

  it("sends the fixed reshoot reasons to the backend in Chinese", () => {
    const panel = readFileSync(join(SRC, "components/canvas2/ShotPanel.vue"), "utf8");
    for (const note of ["接上一段新的结尾画面", "换成商品的新图", "换成角色的新定妆照"]) {
      expect(panel).toContain(`"${note}"`);
      expect(panel).not.toContain(`tx("${note}")`);
    }
  });
});
