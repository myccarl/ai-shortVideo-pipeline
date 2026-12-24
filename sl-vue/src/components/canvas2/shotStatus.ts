// 镜头状态 → 画布节点上的小圆点颜色（和工作台左栏一致）
export function statusDotClass(status: string): string {
  if (status === "locked" || status === "done") return "bg-emerald-600";
  if (status === "waiting_review" || status === "generated") return "bg-amber-500";
  if (status === "in_progress" || status === "dirty") return "bg-blue-600 animate-pulse";
  if (status === "failed" || status === "cancelled") return "bg-rose-600";
  return "bg-neutral-300";
}
