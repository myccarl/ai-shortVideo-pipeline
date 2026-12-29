import { tx } from "@/i18n";
import type { TakeStep } from "@/types/web";

function stateOf(r: TakeStep): string {
  if (r.confirmed) return r.confirmed.result === "refunded" ? tx("已退款") : tx("已扣费");
  if (r.state === "failed") return tx("失败");
  if (r.state !== "returned") return tx("待核实");
  if (r.simulated) return tx("模拟");
  return r.actual_cny == null ? tx("估算") : tx("实测");
}

/** 一步费用：第几版、哪一步、结果和金额，去哪里对账。确认后仍写当时占用的金额。 */
export function stepText(r: TakeStep): string {
  const kinds: Record<string, string> = {
    image: tx("首帧"), video: tx("视频"), review: tx("视频评审"), image_check: tx("首帧检查"),
  };
  const parts = [tx("第 {0} 版 · {1} · {2} · {3} ¥{4}",
    [r.slot, r.retry ? tx("重试") : tx("首次"), kinds[r.kind], stateOf(r), (r.confirmed ?? r).amount_cny.toFixed(2)])];
  if (!r.confirmed && r.actual_cny != null && r.actual_cny !== r.amount_cny) parts.push(tx("· 供应商返回 ¥{0}", [r.actual_cny]));
  if (r.billed_by) parts.push(tx("· 供应商 {0}", [r.billed_by]));
  if (r.task_id) parts.push(tx("· 任务号 {0}", [r.task_id]));
  return parts.join(" ");
}
