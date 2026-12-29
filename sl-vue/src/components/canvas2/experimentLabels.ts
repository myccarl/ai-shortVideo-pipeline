import { tx, txServer } from "@/i18n";

export const platformLabels = (): Record<string, string> => ({
  douyin: tx("抖音"), kuaishou: tx("快手"), shipinhao: tx("视频号"),
  xiaohongshu: tx("小红书"), bilibili: tx("哔哩哔哩"), other: tx("其他"),
});

export function metricLabel(key: string) {
  const columns: Record<string, string> = {
    views: txServer("播放量"), completion_rate: txServer("完播率"), engagement_rate: txServer("互动率"),
    likes: tx("点赞数"), comments: tx("评论数"), shares: tx("分享数"), favorites: tx("收藏数"),
  };
  return columns[key] ?? key;
}

export function engagementSource(source?: string | null) {
  if (source === "platform") return tx("平台统计");
  if (source === "likes+comments+shares+favorites/views") return tx("（点赞 + 评论 + 分享 + 收藏）/ 播放量");
  return source;
}
