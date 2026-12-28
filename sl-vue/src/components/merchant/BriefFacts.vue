<script setup lang="ts">
import { computed } from "vue";
import type { Draft } from "@/api/brief";
import type { Order, Grant } from "@/api/merchant";
import { tx } from "@/i18n";
import { modes } from "./brief";
import BriefSeconds from "./BriefSeconds.vue";

const props = defineProps<{ order: Order; grants: Grant[]; storeName: string }>();
const draft = defineModel<Draft>({ required: true });
const fields = computed(() => props.order.fields);
function removePrice() {
  Object.assign(draft.value, { price_type: "", unit: "", price_card: false, card_ms: 0, transition_ms: 0 });
}
function toggleCard() {
  const d = draft.value;
  d.card_ms = d.price_card ? 5000 : 0;
  d.transition_ms = d.price_card ? 400 : 0;
}
</script>

<template>
  <section class="space-y-5" data-testid="brief-facts">
    <h3>{{ tx("制作人核对") }}</h3>
    <dl class="grid grid-cols-2 gap-3 md:grid-cols-4 border-y border-neutral-200 py-4">
      <div><dt class="hint">{{ tx("适用门店") }}</dt><dd>{{ storeName }}</dd></div>
      <div><dt class="hint">{{ tx("工单价格") }}</dt><dd>{{ fields.price_cny ? '¥' + fields.price_cny : tx("未提供，不出价格卡") }}</dd></div>
      <div><dt class="hint">{{ tx("活动日期") }}</dt><dd>{{ [fields.promo_start, fields.promo_end].filter(Boolean).join(' – ') || '—' }}</dd></div>
      <div><dt class="hint">{{ tx("确认人代号") }}</dt><dd>{{ fields.approver_code || '—' }}</dd></div>
    </dl>
    <p class="hint">{{ tx("价格、活动日期、约定时长和制作上限来自工单。若需调整，请先回到工单修改。") }}</p>
    <div class="fields split">
      <label>{{ tx("行动引导") }}
        <select v-model="draft.mode" name="mode" @change="draft.cta = ''">
          <option v-for="(label, key) in modes" :key="key" :value="key">{{ label }}</option>
        </select>
      </label>
      <label v-if="draft.mode !== 'none'" class="md:col-span-2">{{ tx("引导文案") }}
        <input name="cta" maxlength="80" v-model="draft.cta"
          :placeholder="draft.mode === 'local_store' ? tx('留空不加引导') : tx('留空使用默认购物车文案')" />
      </label>
      <template v-if="fields.price_cny">
        <label>{{ tx("价格类型") }}
          <select name="price-type" v-model="draft.price_type">
            <option value="">{{ tx("待确认") }}</option>
            <option value="regular">{{ tx("日常价") }}</option>
            <option value="promo">{{ tx("活动价") }}</option>
          </select>
        </label>
        <label>{{ tx("计价单位") }}<input name="unit" v-model="draft.unit" maxlength="80" :placeholder="tx('如 杯、份')" /></label>
      </template>
      <label>{{ tx("缺货或限制条件") }}<input :placeholder="tx('没有限制可填无')" name="conditions" v-model="draft.conditions" maxlength="500" /></label>
    </div>
    <div v-if="!fields.price_cny && (draft.price_type || draft.unit || draft.price_card || draft.card_ms || draft.transition_ms)"
      class="caution space-y-2">
      <p>{{ tx("本单已无售价。请清除上版价格类型、单位、价格卡与交叠时长，并逐镜核对文案。") }}</p>
      <button type="button" class="muted" data-testid="clear-price" @click="removePrice">{{ tx("清除旧价格资料") }}</button>
    </div>
    <div v-if="fields.price_cny && draft.path === 'story'" class="space-y-3">
      <label class="check"><input type="checkbox" name="price-card" v-model="draft.price_card" @change="toggleCard" />{{ tx("片尾加价格卡") }}</label>
      <div v-if="draft.price_card" class="fields">
        <BriefSeconds name="card" :label="tx('价格卡（秒）')" v-model="draft.card_ms" />
        <BriefSeconds name="transition" :label="tx('主片与价格卡交叠（秒）')" v-model="draft.transition_ms" />
      </div>
    </div>
    <div>
      <h3>{{ tx("卖点与依据") }}</h3>
      <p class="hint">{{ tx("每条卖点都要有店主确认的原话或本单素材。未核实的优惠请勿写入。") }}</p>
      <div v-for="(claim, i) in draft.claims" :key="i" class="py-3 space-y-3 border-b border-neutral-200">
        <div class="fields split">
          <label>{{ tx("卖点 {0}", [i + 1]) }}<input v-model="claim.text" name="claim" maxlength="500" /></label>
          <label>{{ tx("店主确认的原话") }}<input name="evidence" maxlength="500" v-model="claim.evidence" /></label>
          <label>{{ tx("或选择依据素材") }}
            <select name="claim-grant" v-model="claim.grant_id">
              <option value="">{{ tx("未选择") }}</option>
              <option v-for="g in grants" :key="g.id" :value="g.id">{{ g.name }} · {{ g.source_id }}</option>
            </select>
          </label>
        </div>
        <button type="button" class="text-rose-700 text-xs underline" @click="draft.claims.splice(i, 1)">{{ tx("移除此卖点") }}</button>
      </div>
      <button type="button" class="muted mt-3" data-testid="claim-new" :disabled="draft.claims.length >= 20"
        @click="draft.claims.push({ text: '', grant_id: '', evidence: '' })">＋ {{ tx("添加卖点") }}</button>
    </div>
    <label>{{ tx("转录客户意见（仅内部）") }}<textarea v-model="draft.opinions" name="opinions" maxlength="2000" rows="2" /></label>
  </section>
</template>
