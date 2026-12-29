import { reviewLabels } from "@/review/notes";
import { locale, tx, txServer } from "@/i18n";
import type { EcomJobDetail } from "@/types/ecom";
import type { Scope } from "@/api/merchant";
import type { Source, Span, WebVariant } from "@/api/commercial";

export const variantNames = {
  original: tx("原片"), card: tx("带价格卡"), branded: tx("带品牌"), upload: tx("授权成片"),
};
// Uploaded masters and their local edits have system titles. Web jobs have merchant titles.
export const versionTitle = (source: Source) => source.variant === "upload" ? tx(source.title) : source.title;
export const sceneLabel = (summary: string, withDuration = false) =>
  summary.replace(/（([0-9.]+) 秒）$/, (_, seconds) => withDuration ? tx("（{0}）", [tx("{0} 秒", [seconds])]) : "");

export function visibleVariant(job: EcomJobDetail): WebVariant {
  if (job.branded) return "branded";
  return job.offer_card?.applied ? "card" : "original";
}

export const sameUser = (data: Scope, scope: Scope) =>
  data.workspace_id === scope.workspace_id && data.actor_id === scope.actor_id;

// Price checks quote client copy. Translate the source label and the issue, never the quoted text.
export function priceNotice(line: string) {
  if (locale === "zh") return line;
  const match = /^(?:(S\d+) )?([^「]+)「(.+?)」((?:，|请逐项核实|与已确认简报|缺少可核验).*)$/s.exec(line);
  if (!match) return txServer(line);
  const [, shot, origin, copy, detail] = match;
  const label = [shot, txServer(origin), tx("「{0}」", [copy])].filter(Boolean).join(" ");
  if (!detail.startsWith("，")) return tx(`{0}${detail}`, [label]);
  const issues = detail.slice(1).split(/，(?=(?:活动|适用)条件)/).map(txServer);
  return [label, ...issues].join(" · ");
}
const conflict = "成片文字与确认方案冲突，";
function canvasMessage(detail: string) {
  if (locale === "zh" || !detail.startsWith(conflict)) return txServer(detail);
  const lines = detail.slice(conflict.length).split(/。(?=(?:S\d+ |价格卡|正文|品牌片尾|口播))/);
  return tx(conflict + "{0}", [lines.map(priceNotice).join("\n")]);
}
export const problem = (err: unknown) => {
  const resp = (err as { response?: { status?: number; data?: { detail?: unknown } } })?.response;
  return {
    status: resp?.status,
    message: typeof resp?.data?.detail === "string" ? canvasMessage(resp.data.detail) :
      tx("操作未完成，请核对填写内容后重试。"),
  };
};

export const clock = (ms: number) => {
  const n = Math.max(0, Math.round(ms));
  return String(Math.floor(n / 60000)).padStart(2, "0") + ":" +
    ((n % 60000) / 1000).toFixed(3).padStart(6, "0");
};
const spanLabels = {
  shot: tx("镜头"), freeze: tx("定格"), mixed: tx("与价格卡交叠"), card: tx("价格卡"),
  brand: tx("品牌片尾"), unknown: tx("来源未核实"),
};
export function spanLabel(item: Span) {
  const pieces = [item.shot_id, item.kind === "shot" && item.shot_id ? "" : (spanLabels[item.kind] || spanLabels.unknown)];
  if (item.estimated) pieces.push(tx("估算"));
  return pieces.filter(Boolean).join(" · ");
}
export function locate(items: Span[], ms: number, duration: number) {
  const frame = Math.max(0, Math.min(ms, duration - 1));
  return items.filter(t => frame >= t.start_ms && frame < t.end_ms);
}

export const canvasRoute = (id: string) => ({ name: "commercial-canvas", params: { id } });
export const orderRoute = (order: string) => ({ name: "merchant", query: { order } });
export const missingNames = (keys: string[]) => keys.map(key => ({
  frame: tx("首帧"), clip: tx("原镜"), audio: tx("干声"),
}[key] || key)).join(" / ");

export const transitionNames = {
  fade: tx("叠化"), fadeblack: tx("淡黑"), wipeleft: tx("向左擦除"), wiperight: tx("向右擦除"),
  slideleft: tx("向左推移"), circleopen: tx("圆形展开"),
};

export const handlingNames = reviewLabels();
