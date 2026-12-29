<script setup lang="ts">
import { ref } from "vue";
import { tx } from "@/i18n";
import { ctaNames, statuses, useMerchantDesk } from "./desk";
import BriefPanel from "./BriefPanel.vue";
import GrantForm from "./GrantForm.vue";
import OrderDetail from "./OrderDetail.vue";
import OrderForm from "./OrderForm.vue";
import ProfileForm from "./ProfileForm.vue";

const props = defineProps<{
  workspace: { id: string; name: string }; actor: string; openOrder?: string; canvasEnabled?: boolean;
}>();
const emit = defineEmits<{ reset: [] }>();
const { shop, dashboard, selected, page, loading, pending, busy, error, notice, refresh, save, retry,
  recovery, verifiedAbsent, verify, acknowledge } =
  useMerchantDesk({ workspace_id: props.workspace.id, actor_id: props.actor }, props.openOrder);
const query = ref("");
const brief = ref<InstanceType<typeof BriefPanel>>();

function close() {
  if (page.value === "brief" && selected.value) {
    if (brief.value?.canLeave()) void refresh(selected.value.id);
    return;
  }
  if (page.value === "detail" && props.openOrder) { emit("reset"); return; }
  error.value = notice.value = "";
  page.value = selected.value && (page.value === 'edit' || page.value === 'grant') ? 'detail' : 'list';
}
</script>

<template>
  <div class="merchant max-w-5xl mx-auto text-sm space-y-5">
    <header class="flex flex-wrap gap-4 items-center justify-between">
      <div>
        <p class="text-xs tracking-widest text-gold-700 mb-1">{{ tx("商家空间") }} / {{ workspace.name }} · {{ workspace.id }}</p>
        <h1 class="font-serif text-[32px] leading-tight">{{ shop?.profile.name || tx("建立商家档案") }}</h1>
      </div>
      <div v-if="page === 'list' && shop?.revision" class="flex items-center gap-3">
        <button class="muted" :disabled="busy" @click="notice = ''; refresh()">{{ tx("刷新") }}</button>
        <template v-if="!shop.readonly">
          <button type="button" class="muted" data-testid="profile-open" :disabled="busy" @click="notice = ''; page = 'profile'">{{ tx("商家资料") }}</button>
          <button type="button" class="primary" data-testid="order-new" :disabled="busy" @click="notice = ''; page = 'new'">＋ {{ tx("新建工单") }}</button>
        </template>
      </div>
      <button v-else-if="shop?.revision" type="button" data-testid="order-back" class="muted" :disabled="busy" @click="close">
        ← {{ page === 'edit' || page === 'grant' || page === 'brief' ? tx("工单详情") : tx("全部工单") }}
      </button>
    </header>

    <p v-if="shop?.readonly" class="caution">{{ tx("新建与编辑已关闭，可查阅记录和撤回许可。") }}</p>
    <div v-if="error" role="alert" class="text-rose-700">
      {{ error }}
      <button v-if="!shop && !recovery && !pending" type="button" class="underline" :disabled="busy" @click="refresh()">{{ tx("重新读取") }}</button>
    </div>
    <p v-if="notice" role="status" class="text-emerald-700">{{ notice }}</p>
    <p v-if="loading || pending?.sending" role="status" class="hint">{{ pending?.sending ? tx("正在保存…") : tx("正在读取…") }}</p>
    <div v-else-if="pending" role="alert" data-testid="merchant-pending" class="caution space-y-2">
      <p>{{ tx("保存结果待核对。重试会使用原请求号和原内容。") }} {{ pending.request.request_id }}</p>
      <p v-if="!pending.persisted">{{ tx("会话存储不可用。请在本页重试，刷新会丢失请求号。") }}</p>
      <button type="button" class="muted" data-testid="merchant-retry" @click="retry">{{ tx("用原请求重试") }}</button>
    </div>
    <div v-else-if="recovery" role="alert" data-testid="merchant-recovery" class="caution space-y-2">
      <p>{{ tx("上一次保存结果待核对") }} · {{ recovery }}</p>
      <p v-if="verifiedAbsent">{{ tx("尚无匹配记录，原请求可能仍在处理中。请先核实，避免重复开单。") }}</p>
      <div class="flex flex-wrap gap-3">
        <button type="button" class="muted" data-testid="merchant-verify" @click="verify">{{ tx("重新核对") }}</button>
        <button v-if="verifiedAbsent" type="button" class="muted" data-testid="merchant-ack" @click="acknowledge">{{ tx("已人工核实未保存，继续操作") }}</button>
      </div>
    </div>
    <fieldset v-if="shop && dashboard" :disabled="busy" class="min-w-0">
      <div v-if="page === 'list'" class="space-y-5">
        <details class="bg-white border border-neutral-200 px-5 py-3">
          <summary>{{ tx("商家资料") }} · v{{ shop.revision }} · {{ shop.profile.industry || '—' }} · {{ ctaNames[shop.profile.cta] }}</summary>
          <p>{{ tx("目标顾客") }} · {{ shop.profile.audience || '—' }}</p>
          <p>{{ tx("常用语气") }} · {{ shop.profile.tone || '—' }}</p>
          <p>{{ tx("品牌包") }} · {{ shop.profile.brand_id || '—' }}</p>
          <p>{{ tx("禁止出现的内容") }} · {{ shop.profile.forbidden || '—' }}</p>
          <p>{{ tx("素材使用范围") }} · {{ shop.profile.asset_scope || '—' }}</p>
        </details>
        <p v-if="shop.source_changed" class="caution">{{ tx("品牌来源已变动，请核对绑定。") }}</p>
        <dl class="grid grid-cols-2 md:grid-cols-4 bg-white border border-neutral-200">
          <div v-for="(label, key) in statuses" :key="key" class="px-5 py-4 flex gap-3 items-center justify-between">
            <dt class="text-neutral-600">{{ label }}</dt>
            <dd class="font-serif text-3xl text-gold-700">{{ dashboard.counts[key] ?? 0 }}</dd>
          </div>
        </dl>
        <section class="sheet">
          <div class="flex flex-wrap items-center justify-between gap-3">
            <h2>{{ tx("制作工单") }} · {{ dashboard.orders.length }}</h2>
            <input v-if="dashboard.orders.length" v-model.trim="query" type="search" class="sm:max-w-64"
              :placeholder="tx('搜索单品或工单号')" :aria-label="tx('搜索单品或工单号')" />
          </div>
          <p v-if="!dashboard.orders.length" class="text-center py-8 text-neutral-500">{{ tx("还没有工单。选择「新建工单」记录首个单品的需求。") }}</p>
          <div v-else class="divide-y divide-neutral-200" data-testid="order-list">
            <button v-for="order in dashboard.orders.filter(o => (o.fields.product + ' ' + o.id).toLowerCase().includes(query.toLowerCase()))"
              :key="order.id" type="button" class="order-row" data-testid="order-item" @click="notice = ''; refresh(order.id)">
              <span><strong class="block mb-1">{{ order.fields.product || tx("未命名单品") }}</strong><span class="hint">{{ order.id }} · v{{ order.revision }}</span></span>
              <span>{{ tx("交稿日") }} · {{ order.fields.due_date || '—' }}</span>
              <span>{{ tx("本次选用") }} · {{ order.grants.filter(g => g.selected).length }}</span>
              <span class="text-gold-700">{{ statuses[order.status] }} →</span>
            </button>
          </div>
        </section>
      </div>
      <ProfileForm v-else-if="page === 'profile'" :shop="shop" @save="save" @back="close" />
      <OrderForm v-else-if="page === 'new' || page === 'edit'" :shop="shop" :order="page === 'edit' ? selected : undefined" @save="save" @back="close" />
      <GrantForm v-else-if="page === 'grant' && selected" :order="selected" :shop="shop" @save="save" @back="close" />
      <BriefPanel v-else-if="page === 'brief' && selected" ref="brief" :key="selected.id"
        :order="selected" :shop="shop" @back="close" />
      <OrderDetail v-else-if="selected" :key="selected.id + ':' + selected.revision" :order="selected" :shop="shop"
        :canvas-enabled="canvasEnabled" @brief="notice = ''; page = 'brief'" @edit="notice = ''; page = 'edit'" @grant="notice = ''; page = 'grant'" @save="save" />
    </fieldset>
  </div>
</template>

<style>
.merchant { overflow-wrap: anywhere; }
.merchant .sheet { @apply space-y-5 bg-white border border-neutral-200 px-4 py-5 md:p-7; }
.merchant h2 { @apply font-serif text-2xl font-black; }
.merchant h3 { @apply text-base text-gold-700 font-medium; }
.merchant .hint { @apply text-neutral-500 text-xs leading-5; }
.merchant .caution { @apply bg-amber-50 border-l-2 border-amber-500 px-4 py-3 text-amber-700; }
.merchant .fields { @apply grid gap-4 sm:grid-cols-2; }
.merchant .split { @apply lg:grid-cols-3; }
.merchant label { @apply grid gap-2 text-neutral-700 min-w-0; }
.merchant .check { @apply flex items-center gap-2; }
.merchant input:not([type=checkbox]), .merchant select, .merchant textarea {
  @apply min-w-0 max-w-full block w-full p-2.5 border border-neutral-200 text-neutral-900 bg-ink;
}
.merchant .order-row { @apply grid grid-cols-2 md:grid-cols-[2fr_1.4fr_1fr_1fr] gap-3 items-center text-left text-neutral-700 w-full px-2 py-4 hover:bg-neutral-50; }
.merchant summary { @apply cursor-pointer text-neutral-600; }
.merchant details p { @apply text-sm mt-2; }
.merchant footer { @apply flex gap-3 border-t border-neutral-200 pt-4; }
.merchant .primary { @apply px-4 py-2.5 font-semibold text-ink bg-gold-300 hover:bg-gold-700; }
.merchant .muted { @apply px-4 py-2.5 text-neutral-800 border border-neutral-300 hover:bg-neutral-100; }
.merchant button:disabled { @apply opacity-50 cursor-not-allowed; }
</style>
