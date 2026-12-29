import { locale, tx } from "@/i18n";

export type Note = { text: string; category: string; start_ms: number | null; end_ms: number | null };
// Only the platform name is localizable. Preserve custom channels and account handles.
export const channelName = (name: string) =>
  ["抖音", "快手", "视频号", "小红书", "哔哩哔哩", "B站"].includes(name) ? tx(name) : name;
export const categories = ["画面", "商品", "价格", "口播", "声音", "字幕", "封面", "其他"];
export function stamp(ms: number) {
  return String(Math.floor(ms / 60000)).padStart(2, "0") + ":" + ((ms % 60000) / 1000).toFixed(3).padStart(6, "0");
}
export const when = (n: Note) => n.start_ms === null ? tx("整片") :
  stamp(n.start_ms) + (n.end_ms === null ? "" : " – " + stamp(n.end_ms));

export function reviewDate(value: string) {
  return new Date(value).toLocaleString(locale, { hour12: false });
}

export function randomKey() {
  return Array.from(crypto.getRandomValues(new Uint8Array(32)), b => b.toString(16).padStart(2, "0")).join("");
}

export const reviewLabels = () => ({
  pending: tx("待处理"), clarify: tx("待澄清"), working: tx("处理中"), done: tx("已处理"), skipped: tx("暂不修改"),
});
