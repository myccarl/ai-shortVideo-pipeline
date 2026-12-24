<script setup lang="ts">
import type { TakeBatch } from "@/types/web";

defineProps<{ batch: TakeBatch }>();
const states: Record<string, string> = {
  done: "已完成", partial: "部分成功", failed: "重拍失败", expired: "报价已变动",
  cancelled: "已取消", interrupted: "已中断", running: "正在重拍", queued: "排队中",
};
const labels: Record<string, string> = { image: "首帧", video: "视频", review: "视频评审", image_check: "首帧检查" };
</script>

<template>
  <details class="rounded-xl border border-neutral-200 p-2.5 text-xs text-neutral-700" data-testid="take-receipt">
    <summary class="cursor-pointer">
      上次重拍 · {{ states[batch.status] }} · {{ batch.versions?.length ?? 0 }}/{{ batch.quote.candidates }} 版
      <span v-if="batch.settled_cny != null"> · {{ batch.billing_status === "unverified" ? "待核实" : "结算" }} ¥{{ batch.settled_cny.toFixed(2) }} · 释放 ¥{{ batch.released_cny?.toFixed(2) }}</span>
    </summary>
    <div class="mt-2 space-y-1 break-all">
      <p>批次 {{ batch.batch_id }}</p>
      <p>请求 {{ batch.request_id }} · 确认预扣 ¥{{ batch.quote.total_cny.toFixed(2) }}</p>
      <p>原报价 · 图片 ¥{{ batch.quote.image_cny.toFixed(2) }} · 视频 ¥{{ batch.quote.video_cny.toFixed(2) }}
        · 评审 ¥{{ batch.quote.review_cny.toFixed(2) }} · 重试 ¥{{ batch.quote.retry_cny.toFixed(2) }}
        · 合成 ¥{{ batch.quote.compose_cny.toFixed(2) }}</p>
      <p v-for="v in batch.versions" :key="v.slot">第 {{ v.slot }} 版 → v{{ v.n }}</p>
      <p v-if="batch.failed?.length" class="text-rose-700">未成功的序号 {{ batch.failed.join('、') }}</p>
      <p v-for="r in batch.receipts" :key="r.id">第 {{ r.slot }} 版 · {{ r.retry ? '重试' : '首次' }} · {{ labels[r.kind] }}
        · {{ r.state === 'failed' ? '失败' : r.state !== 'returned' ? '待核实' : r.simulated ? '模拟' : r.actual_cny == null ? '估算' : '实测' }}
        ¥{{ r.amount_cny.toFixed(2) }}<span v-if="r.actual_cny != null && r.actual_cny !== r.amount_cny"> · 供应商返回 ¥{{ r.actual_cny }}</span>
      </p>
    </div>
  </details>
</template>
