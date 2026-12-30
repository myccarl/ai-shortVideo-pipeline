/**
 * 中文 / English / Русский。中文原文就是键：tx("镜头 {0}", [n])。缺译文时显示中文，不会空白。
 * 英文里 {0|shot|shots} 按第 0 个参数的数量选单复数。
 * 俄语用 {0|кадр|кадра|кадров} 表示 one / few / many。
 * 切换语言会刷新页面，所以模块顶层的常量也可以直接用 tx()。
 */
export type Locale = "zh" | "en" | "ru";
const KEY = "ui_locale";
const russianPlurals = new Intl.PluralRules("ru");

function initial(): Locale {
  try {
    const saved = localStorage.getItem(KEY);
    if (saved === "zh" || saved === "en" || saved === "ru") return saved;
  } catch { /* 隐私模式下读不到就按浏览器语言 */ }
  if (typeof navigator === "undefined" || /^zh/i.test(navigator.language)) return "zh";
  return /^ru(?:-|$)/i.test(navigator.language) ? "ru" : "en";
}

export let locale: Locale = "zh";
let messages: Record<string, string> = {};
let patterns: { test: RegExp; to: string }[] = [];

const fixed = (zh: string) => zh.replace(/\{\d\}/g, "").length;

/** 启动时、加载任何页面代码之前调用一次。 */
export async function setupLocale(next: Locale = initial()): Promise<void> {
  locale = next;
  if (typeof document !== "undefined") document.documentElement.lang = next === "zh" ? "zh-CN" : next;
  if (next === "zh") {
    messages = {};
    patterns = [];
    return;
  }
  const [ui, server] = next === "ru"
    ? await Promise.all([import("./ru"), import("./server.ru")])
    : await Promise.all([import("./en"), import("./server.en")]);
  messages = { ...server.default, ...ui.default };
  patterns = Object.entries(messages).filter(([zh]) => /\{\d\}/.test(zh) && zh.replace(/\{\d\}|\s/g, "").length > 1)
    .sort(([a], [b]) => fixed(b) - fixed(a) || a.length - b.length) // 固定文字多的句式先试
    .map(([zh, to]) => {
      const order: string[] = [];
      const source = zh.split(/(\{\d\})/).map((part) => {
        if (!/^\{\d\}$/.test(part)) return part.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
        order.push(part[1]);
        return "([\\s\\S]*?)";
      }).join("");
      // 占位符按出现顺序重新编号，译文里跟着换
      return { test: new RegExp(`^${source}$`), to: to.replace(/\{(\d)/g, (_, n) => `{${order.indexOf(n)}`) };
    });
}

export function switchLocale(next: Locale): void {
  try {
    localStorage.setItem(KEY, next);
  } catch { /* 存不下就只对这次刷新无效 */ }
  location.reload();
}

function fill(text: string, args: readonly unknown[]): string {
  return text.replace(/\{(\d+)(?:\|([^|}]*)\|([^|}]*)(?:\|([^}]*))?)?\}/g, (_, n, one, other, many) => {
    const value = args[Number(n)];
    if (many !== undefined) {
      const form = russianPlurals.select(Number(value));
      return form === "one" ? one : form === "many" ? many : other;
    }
    if (other !== undefined) return Number(value) === 1 ? one : other;
    return value === null || value === undefined ? "" : String(value);
  });
}

export function tx(text: string, args: readonly unknown[] = []): string {
  if (locale === "zh") return args.length ? fill(text, args) : text;
  const key = text.trim();
  const hit = messages[key];
  return fill(hit === undefined ? text : text.replace(key, () => hit), args);
}

/** 后端返回的整句中文：先查整句，再按带占位符的句式匹配；认不出就原样显示。 */
export function txServer(text: string): string {
  if (locale === "zh") return text;
  if (text.includes("\n")) return text.split("\n").map(txServer).join("\n");
  if (!/[\u4e00-\u9fff。]/.test(text)) return text.replace(/（/g, " (").replace(/）/g, ")");
  const key = text.trim();
  if (messages[key] !== undefined) return text.replace(key, () => messages[key]);
  if (key.endsWith("，请恢复原素材或重新报价确认") && key.includes("、")) {
    return key.split("、").map(txServer).join(" · ");
  }
  // QualityReport.format_summary_line groups several warnings into one notification.
  const summary = /^⚠️ 本次成片有 (\d+) 项降级：(.+)$/.exec(key);
  if (summary) {
    const warnings = summary[2].split(/；(?=[A-Z_0-9]+（)/).map(item =>
      item.replace(/^([A-Z_0-9]+)（(.+)）$/, (_, code, message) => `${code} (${txServer(message)})`));
    return `⚠️ ${tx("{0} 项降级", [summary[1]])} · ${warnings.join(" · ")}`;
  }
  if (key.length > 400) return text; // 方案全文这类长内容本来就是中文，不逐条比对
  for (const { test, to } of patterns) {
    const found = test.exec(key);
    if (found) return text.replace(key, () => fill(to, found.slice(1).map((part) => (part === key ? part : txServer(part)))));
  }
  return text;
}
