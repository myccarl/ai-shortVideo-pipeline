<script setup lang="ts">
import { computed } from "vue";
import type { Change, Merchant, Order } from "@/api/merchant";
import { tx, txServer } from "@/i18n";
import { channelName } from "@/review/notes";
import { ctaNames, memberName, statuses } from "./desk";
import CanvasTransfer from "@/components/commercial/CanvasTransfer.vue";
import GrantRecord from "./GrantRecord.vue";

const props = defineProps<{ order: Order; shop: Merchant; canvasEnabled?: boolean }>();
defineEmits<{ save: [change: Change]; edit: []; brief: []; grant: [] }>();
const member = (id: string) => memberName(props.shop.members.find(m => m.id === id)?.name || id);
const facts = computed(() => {
  const f = props.order.fields;
  const money = (v: string) => v ? '¥' + v : '';
  return [
    [tx("发布渠道"), channelName(f.channel)],
    [tx("约定时长（秒）"), f.seconds],
    [tx("交稿日"), f.due_date && f.due_date + ' · ' + f.timezone],
    [tx("费用方式"), f.fee_mode === 'free' ? tx("免费试做") : f.fee_mode === 'paid' ? tx("付费制作") : ''],
    [tx("修改轮数"), f.rounds],
    [tx("内部预算上限（元）"), money(f.budget_cny)],
    [tx("商品售价（元）"), money(f.price_cny)],
    [tx("活动日期"), [f.promo_start, f.promo_end].filter(Boolean).join(' – ')],
    [tx("关联商品"), f.product_id],
    [tx("经办人"), member(f.assignee_id)],
    [tx("确认人代号"), f.approver_code],
    [tx("联系人代号"), f.contact_ref],
  ];
});
</script>

<template>
  <section class="sheet" data-testid="order-detail">
    <div class="flex gap-3 flex-wrap items-center justify-between">
      <div>
        <span class="text-xs text-gold-700">{{ statuses[order.status] }} · {{ order.id }} · v{{ order.revision }}</span>
        <h2>{{ order.fields.product || tx("未命名单品") }}</h2>
      </div>
      <div class="flex flex-wrap gap-2">
        <button type="button" class="muted" v-if="!shop.readonly" data-testid="order-edit" @click="$emit('edit')">{{ tx("编辑工单") }}</button>
        <button type="button" class="primary" data-testid="brief-open" @click="$emit('brief')">{{ tx("门店简报与脚本") }}</button>
      </div>
    </div>
    <p v-if="order.profile_changed" class="caution">{{ tx("门店资料已更新，本单保留开单时的资料。") }}</p>
    <p v-if="order.source_changed" class="caution">{{ tx("关联来源有变动，使用前请核实原件和许可。") }}</p>
    <p v-if="order.missing.length" class="caution" data-testid="order-missing">{{ tx("待补齐") }} · {{ order.missing.map(txServer).join(' / ') }}</p>
    <div class="border-y border-neutral-200 py-4 space-y-2">
      <p><span class="text-neutral-500 mr-3">{{ tx("制作目标") }}</span>{{ order.fields.goal || '—' }}</p>
      <p class="whitespace-pre-line"><span class="text-neutral-500 mr-3">{{ tx("需求原话") }}</span>{{ order.fields.request_text || '—' }}</p>
    </div>
    <dl class="grid gap-4 grid-cols-2 md:grid-cols-3">
      <div v-for="[k, v] in facts" :key="String(k)">
        <dt class="text-xs mb-1 text-neutral-500">{{ k }}</dt><dd>{{ v || v === 0 ? v : '—' }}</dd>
      </div>
    </dl>
    <CanvasTransfer v-if="canvasEnabled && !shop.readonly" :order="order" />
    <details>
      <summary>{{ tx("开单资料") }} · {{ order.profile.name }} · v{{ order.profile_revision }}</summary>
      <p>{{ order.profile.industry }} · {{ order.profile.audience }} · {{ order.profile.tone }} · {{ ctaNames[order.profile.cta] }}</p>
      <p>{{ tx("品牌包") }} · {{ order.profile.brand_id || '—' }}</p>
      <p>{{ tx("禁止出现的内容") }} · {{ order.profile.forbidden || '—' }}</p>
      <p>{{ tx("素材使用范围") }} · {{ order.profile.asset_scope || '—' }}</p>
    </details>
    <div class="border-t border-neutral-200 pt-4 flex gap-3 items-center justify-between flex-wrap">
      <h3>{{ tx("素材授权") }} · {{ order.grants.length }}</h3>
      <button v-if="!shop.readonly" class="primary" data-testid="grant-new" @click="$emit('grant')">{{ tx("登记素材授权") }}</button>
    </div>
    <p v-if="!order.grants.length" class="hint">{{ tx("尚未登记素材。登记前不得制作、外送或公开。") }}</p>
    <GrantRecord v-for="g in order.grants" :key="g.id" :grant="g" :order-id="order.id" :readonly="shop.readonly" @save="$emit('save', $event)" />
    <details>
      <summary>{{ tx("工单记录") }} · {{ order.history.length }}</summary>
      <p v-for="(entry,i) in order.history" :key="i" class="hint">
        v{{ entry.revision }} · {{ txServer(entry.event) }} · {{ member(entry.actor_id) }} · {{ entry.at }}
      </p>
    </details>
  </section>
</template>
