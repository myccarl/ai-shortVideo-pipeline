<script setup lang="ts">
import { locale, tx, txServer } from "@/i18n";
import type { UsageCharge } from "@/types/account";
import type { ChargeResult, TakeStep } from "@/types/web";
import { stepText } from "@/utils/takeStep";

/** confirmable：管理员可以确认待核实的费用 */
defineProps<{ charges: UsageCharge[]; confirmable?: boolean; busy?: boolean }>();
const emit = defineEmits<{ (e: "confirm", charge: UsageCharge, step: TakeStep, result: ChargeResult): void }>();
const minute = (iso: string) => iso.slice(0, 16).replace("T", " ");

function chargeTitle({kind, title}: UsageCharge) {
  if (kind === "experiment_batch") {
    if (title === "实验批量续办（跨月增量）") return txServer(title);
    return title.replace(/^(.+) 批量渲染$/, (_, name) => tx("{0} 批量渲染", [name]));
  }
  if (kind === "effect" || kind === "clip_regen" || (kind === "ecom" && title === "起草价格卡卖点")) return txServer(title);
  if (kind !== "photo_story" || locale === "zh") return title;
  return title.split(" · ").map(part => part.split("、").map(txServer).join(", ")).join(" · ");
}

const STATUS: Record<string, string> = { reserved: tx("进行中（按预估占用）"), settled: tx("已结算"), released: tx("已退回"), unverified: tx("待核实（暂按估价）") };
</script>

<template>
  <table class="w-full text-sm">
    <thead>
      <tr class="text-left text-xs text-neutral-500 border-b border-neutral-100">
        <th class="py-1.5 font-normal">{{ tx("时间") }}</th>
        <th class="py-1.5 font-normal">{{ tx("用途") }}</th>
        <th class="py-1.5 font-normal">{{ tx("状态") }}</th>
        <th class="py-1.5 font-normal text-right">{{ tx("金额") }}</th>
      </tr>
    </thead>
    <tbody>
      <tr v-for="(c, i) in charges" :key="i" class="border-b border-neutral-50">
        <td class="py-1.5 pr-3 text-neutral-500 whitespace-nowrap">{{ minute(c.created_at) }}</td>
        <td class="py-1.5">{{ txServer(c.kind_label) }}<span v-if="c.title" class="text-neutral-500"> · {{ chargeTitle(c) }}</span>
          <div v-if="['clip_regen', 'clip_reshoot'].includes(c.kind) && c.ref_id.length === 32"
            class="text-xs text-neutral-500 break-all">{{ tx("批次 {0}", [c.ref_id]) }}</div>
          <div v-for="r in c.receipts" :key="r.id" class="text-xs text-neutral-500 break-all" data-testid="charge-step">
            {{ stepText(r) }}
            <div v-if="r.confirmed">{{ tx("确认于 {0}", [minute(r.confirmed.at)]) }} {{ r.confirmed.by }}</div>
            <div v-else-if="confirmable" class="space-x-3">
              <button type="button" class="text-blue-700" :disabled="busy" @click="emit('confirm', c, r, 'charged')">{{ tx("确认已扣费") }}</button>
              <button type="button" class="text-blue-700" :disabled="busy" @click="emit('confirm', c, r, 'refunded')">{{ tx("确认已退款") }}</button>
            </div>
          </div>
        </td>
        <td class="py-1.5 text-neutral-500">{{ STATUS[c.status] ?? c.status }}</td>
        <td class="py-1.5 text-right tabular-nums">¥{{ c.amount_cny.toFixed(c.kind === "story_write" ? 4 : 2) }}</td>
      </tr>
      <tr v-if="!charges.length">
        <td colspan="4" class="py-3 text-center text-neutral-400">{{ tx("本月还没有付费生成") }}</td>
      </tr>
    </tbody>
  </table>
</template>
