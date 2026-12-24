import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import { setupLocale, tx, txServer } from "@/i18n";
import en from "@/i18n/en";
import server from "@/i18n/server.en";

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
