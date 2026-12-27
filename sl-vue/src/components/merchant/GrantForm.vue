<script setup lang="ts">
import { computed, reactive, ref } from "vue";
import { tx } from "@/i18n";
import type { Change, GrantFields, Merchant, Order } from "@/api/merchant";
import { sourceNames } from "./desk";

const props = defineProps<{ shop: Merchant; order: Order }>();
const emit = defineEmits<{ save: [change: Change]; back: [] }>();
const grant = reactive<GrantFields>({
  kind: "manual", source_id: "", source_digest: "", owner: "", evidence_ref: "", expires_on: "",
  production: false, services: [], reviewers: [], showcase: false,
});
const refs = computed(() => props.shop.sources.filter(s => s.kind === grant.kind));
const services = ref("");
const reviewers = ref("");
const split = (line: string) => line.split(/[,，、\n]/).map(s => s.trim()).filter(Boolean);
const granting = computed(() => grant.production || grant.showcase || !!split(services.value).length || !!split(reviewers.value).length);
const invalid = computed(() => [services.value, reviewers.value].some(s => {
  const values = split(s);
  return values.length > 20 || values.includes("*") || values.some(v => v.length > 64) || new Set(values).size !== values.length;
}));

function submit() {
  const source = refs.value.find(s => s.id === grant.source_id);
  if (invalid.value || (grant.kind !== "manual" && !source)) return;
  emit("save", { orderId: props.order.id, grant: {
    ...grant, source_digest: source?.digest ?? "", services: split(services.value), reviewers: split(reviewers.value),
  } });
}
</script>

<template>
  <form class="sheet" autocomplete="off" @submit.prevent="submit">
    <h2>{{ tx("登记素材授权") }}</h2>
    <p class="hint">{{ tx("每份素材单独登记。引用仅限本店资料库，手工登记仅填台账编号。") }}</p>
    <div class="fields">
      <label>{{ tx("来源") }}
        <select v-model="grant.kind" name="kind" @change="grant.source_id = ''">
          <option v-for="(name, key) in sourceNames" :key="key" :value="key">{{ name }}</option>
        </select>
      </label>
      <label v-if="grant.kind === 'manual'">{{ tx("素材编号") }} *
        <input v-model.trim="grant.source_id" required name="source_id" maxlength="64" placeholder="IMG-01" />
      </label>
      <label v-else>{{ tx("选择素材") }} *
        <select v-model="grant.source_id" required name="source_id">
          <option value="" disabled>{{ refs.length ? tx("请选择") : tx("暂无可用素材") }}</option>
          <option v-for="s in refs" :key="s.id" :value="s.id">{{ s.name }} · {{ s.id }}</option>
        </select>
      </label>
      <label>{{ tx("权属方") }}<input v-model.trim="grant.owner" name="owner" maxlength="100" :required="granting" /></label>
      <label>{{ tx("授权凭证编号") }}<input v-model.trim="grant.evidence_ref" name="evidence_ref" maxlength="64" :required="granting" placeholder="AUTH-01" /></label>
      <label>{{ tx("保留至") }}<input v-model="grant.expires_on" name="expires_on" type="date" :required="granting" /></label>
    </div>
    <h3>{{ tx("本单允许的用途") }}</h3>
    <p class="hint">{{ tx("各项独立，默认全部关闭。开启任一用途须填写权属、凭证和保留期限。仅记录许可，不会发送素材或调用模型。") }}</p>
    <div class="fields">
      <label class="check"><input v-model="grant.production" name="production" type="checkbox" />{{ tx("允许内部制作") }}</label>
      <label class="check"><input v-model="grant.showcase" name="showcase" type="checkbox" />{{ tx("允许公开案例") }}</label>
      <label>{{ tx("可接收素材的外部服务名称") }}<input v-model.trim="services" name="services" :placeholder="tx('留空即禁止')" /></label>
      <label>{{ tx("可审看的客户代号") }}<input v-model.trim="reviewers" name="reviewers" :placeholder="tx('留空即禁止')" /></label>
    </div>
    <p class="hint" :class="{ caution: invalid }">{{ tx("多项以逗号分隔，最多 20 个不同名称，每项最多 64 字。") }}</p>
    <footer>
      <button type="submit" data-testid="grant-save" class="primary" :disabled="invalid">{{ tx("保存授权记录") }}</button>
      <button type="button" class="muted" @click="emit('back')">{{ tx("取消") }}</button>
    </footer>
  </form>
</template>
