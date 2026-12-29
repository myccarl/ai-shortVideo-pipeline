<script setup lang="ts">
import { tx } from "@/i18n";
import type { TakeBatch } from "@/types/web";

defineProps<{ batch: TakeBatch }>();
const states: Record<string, string> = {
  done: tx("已完成"), partial: tx("部分成功"), failed: tx("重拍失败"), expired: tx("报价已变动"),
  cancelled: tx("已取消"), interrupted: tx("已中断"), running: tx("正在重拍"), queued: tx("排队中"),
};
const labels: Record<string, string> = { image: tx("首帧"), video: tx("视频"), review: tx("视频评审"), image_check: tx("首帧检查") };
</script>

<template>
  <details class="rounded-xl border border-neutral-200 p-2.5 text-xs text-neutral-700" data-testid="take-receipt">
    <summary class="cursor-pointer">
      {{ tx("上次重拍 · {0} · {1}/{2} 版", [states[batch.status], batch.versions?.length ?? 0, batch.quote.candidates]) }}
      <span v-if="batch.settled_cny != null"> {{ tx("· {0} ¥{1} · 释放 ¥{2}", [batch.billing_status === "unverified" ? tx("待核实") : tx("结算"), batch.settled_cny.toFixed(2), batch.released_cny?.toFixed(2)]) }}</span>
    </summary>
    <div class="mt-2 space-y-1 break-all">
      <p>{{ tx("批次 {0}", [batch.batch_id]) }}</p>
      <p>{{ tx("请求 {0} · 确认预扣 ¥{1}", [batch.request_id, batch.quote.total_cny.toFixed(2)]) }}</p>
      <p>{{ tx("原报价 · 图片 ¥{0} · 视频 ¥{1} · 评审 ¥{2} · 重试 ¥{3} · 合成 ¥{4}", [batch.quote.image_cny.toFixed(2), batch.quote.video_cny.toFixed(2), batch.quote.review_cny.toFixed(2), batch.quote.retry_cny.toFixed(2), batch.quote.compose_cny.toFixed(2)]) }}</p>
      <p v-for="v in batch.versions" :key="v.slot">{{ tx("第 {0} 版 → v{1}", [v.slot, v.n]) }}</p>
      <p v-if="batch.failed?.length" class="text-rose-700">{{ tx("未成功的序号 {0}", [batch.failed.join(tx('、'))]) }}</p>
      <p v-for="r in batch.receipts" :key="r.id">{{ tx("第 {0} 版 · {1} · {2} · {3} ¥{4}", [r.slot, r.retry ? tx("重试") : tx("首次"), labels[r.kind], r.state === 'failed' ? tx("失败") : r.state !== 'returned' ? tx("待核实") : r.simulated ? tx("模拟") : r.actual_cny == null ? tx("估算") : tx("实测"), r.amount_cny.toFixed(2)]) }}<span v-if="r.actual_cny != null && r.actual_cny !== r.amount_cny"> {{ tx("· 供应商返回 ¥{0}", [r.actual_cny]) }}</span><span v-if="r.task_id"> {{ tx("· 任务号 {0}", [r.task_id]) }}</span>
      </p>
    </div>
  </details>
</template>
