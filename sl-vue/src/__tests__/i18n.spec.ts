import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { afterEach, describe, expect, it } from "vitest";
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

  it("keeps the same slots and leaves no Chinese punctuation in English", () => {
    for (const [zh, text] of Object.entries(en)) expect(slots(text), zh).toBe(slots(zh));
    for (const [zh, text] of Object.entries({ ...server, ...en })) {
      // 后端的长提示可以省掉用不上的数，但不能多出没有来源的
      for (const slot of text.match(/\{\d+/g) ?? []) expect(zh).toContain(slot);
      expect(text, zh).not.toMatch(/[，。；：（）]/);
    }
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
