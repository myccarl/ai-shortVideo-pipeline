<script setup lang="ts">
import { computed, reactive, ref } from "vue";
import { tx } from "@/i18n";
import { memberName } from "./desk";
import type { Change, Fields, Merchant, Order } from "@/api/merchant";

const props = defineProps<{ shop: Merchant; order?: Order }>();
const emit = defineEmits<{ save: [change: Change]; back: [] }>();
const rebind = ref(false);
const fields = reactive<Fields>(props.order ? { ...props.order.fields } : {
  assignee_id: props.shop.actor_id, approver_code: "", contact_ref: "", product: "", product_id: "",
  goal: "", channel: "", seconds: null, due_date: "", timezone: "Asia/Shanghai", fee_mode: "",
  rounds: null, budget_cny: "", request_text: "", price_cny: "", promo_start: "", promo_end: "",
});
const products = computed(() => props.shop.sources.filter(s => s.kind === "product"));
const money = "[0-9]{1,8}(?:[.][0-9]{1,2})?";
const codeError = computed(() => [fields.contact_ref, fields.approver_code].some(value =>
  !/^[\p{Script=Han}A-Za-z0-9_.-]*$/u.test(value) || /\d{11}/.test(value.replaceAll("-", ""))));
const numberOrNull = (v: number | null) => typeof v === "number" ? v : null;

function submit() {
  if (codeError.value) return;
  const source = products.value.find(p => p.id === fields.product_id);
  emit("save", {
    fields: { ...fields, seconds: numberOrNull(fields.seconds), rounds: numberOrNull(fields.rounds) },
    orderId: props.order?.id,
    ...(source && (rebind.value || source.id !== props.order?.fields.product_id) ? { source_digest: source.digest } : {}),
  });
}
</script>

<template>
  <form class="sheet" autocomplete="off" @submit.prevent="submit">
    <h2>{{ order ? tx("编辑工单") : tx("新建工单") }}</h2>
    <p class="hint">{{ tx("资料未齐可先保存。联系人仅填内部代号，不填写电话、地址或私信。") }}</p>
    <div class="fields">
      <label>{{ tx("单品名称") }}<input v-model.trim="fields.product" name="product" maxlength="120" :placeholder="tx('例如桂花拿铁')" /></label>
      <label>{{ tx("关联商品") }}
        <select v-model="fields.product_id" name="product_id">
          <option value="">{{ tx("暂不关联") }}</option>
          <option v-if="fields.product_id && !products.some(p => p.id === fields.product_id)" :value="fields.product_id">{{ tx("原引用已不可用") }}</option>
          <option v-for="item in products" :key="item.id" :value="item.id">{{ item.name }} · {{ item.id }}</option>
        </select>
      </label>
      <p v-if="order?.fields.product_id && fields.product_id !== order.fields.product_id"
        class="caution col-span-full" data-testid="product-change-warning">
        {{ tx("保存后，原商品将移出本次制作。历史记录保留，换回原商品需重新登记许可。") }}
      </p>
      <label v-if="order?.source_changed && fields.product_id && fields.product_id === order.fields.product_id && products.some(p => p.id === fields.product_id)" class="check col-span-full">
        <input v-model="rebind" type="checkbox" name="rebind" />{{ tx("已核对商品，更新引用至当前版本") }}
      </label>
      <label>{{ tx("制作目标") }}<input v-model.trim="fields.goal" name="goal" maxlength="500" /></label>
      <label>{{ tx("发布渠道") }}<input v-model.trim="fields.channel" name="channel" maxlength="80" /></label>
      <label class="col-span-full">{{ tx("需求原话") }}<textarea v-model.trim="fields.request_text" name="request_text" rows="3" maxlength="2000" /></label>
    </div>
    <h3>{{ tx("制作与交稿约定") }}</h3>
    <div class="fields split">
      <label>{{ tx("费用方式") }}
        <select v-model="fields.fee_mode" name="fee_mode">
          <option value="">{{ tx("待确认") }}</option>
          <option value="free">{{ tx("免费试做") }}</option><option value="paid">{{ tx("付费制作") }}</option>
        </select>
      </label>
      <label>{{ tx("内部预算上限（元）") }}
        <input v-model.trim="fields.budget_cny" inputmode="decimal" name="budget_cny" :pattern="money" :title="tx('金额最多两位小数')" />
      </label>
      <label>{{ tx("约定时长（秒）") }}<input v-model.number="fields.seconds" type="number" min="1" max="600" name="seconds" /></label>
      <label>{{ tx("修改轮数") }}<input v-model.number="fields.rounds" type="number" min="0" max="99" name="rounds" /></label>
      <label>{{ tx("交稿日") }}<input v-model="fields.due_date" type="date" name="due_date" /></label>
      <label>{{ tx("时区") }}<input v-model.trim="fields.timezone" name="timezone" maxlength="64" placeholder="Asia/Shanghai" /></label>
      <label>{{ tx("商品售价（元）") }}<input v-model.trim="fields.price_cny" inputmode="decimal" name="price_cny" :pattern="money" :title="tx('金额最多两位小数')" /></label>
      <label>{{ tx("活动开始") }}<input v-model="fields.promo_start" type="date" name="promo_start" /></label>
      <label>{{ tx("活动结束") }}<input v-model="fields.promo_end" type="date" name="promo_end" :min="fields.promo_start" /></label>
    </div>
    <h3>{{ tx("客户与经办人") }}</h3>
    <div class="fields split">
      <label>{{ tx("经办人") }}
        <select v-model="fields.assignee_id" name="assignee_id">
          <option v-if="!shop.members.some(m => m.id === fields.assignee_id)" :value="fields.assignee_id" disabled>{{ tx("请重新指定") }}</option>
          <option v-for="m in shop.members" :key="m.id" :value="m.id">{{ memberName(m.name) }} · {{ m.id }}</option>
        </select>
      </label>
      <label>{{ tx("确认人代号") }}<input v-model.trim="fields.approver_code" name="approver_code" maxlength="64" /></label>
      <label>{{ tx("联系人代号") }}<input v-model.trim="fields.contact_ref" name="contact_ref" maxlength="64" /></label>
    </div>
    <p v-if="codeError" class="caution" role="alert">{{ tx("仅填代号，可用汉字、字母、数字、点、短横线和下划线，勿填手机号。") }}</p>
    <footer>
      <button type="submit" class="primary" data-testid="order-save" :disabled="codeError">{{ tx("保存工单") }}</button>
      <button type="button" class="muted" @click="emit('back')">{{ tx("取消") }}</button>
    </footer>
  </form>
</template>
