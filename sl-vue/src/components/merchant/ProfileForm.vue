<script setup lang="ts">
import { computed, reactive, ref } from "vue";
import { tx } from "@/i18n";
import type { Change, Merchant } from "@/api/merchant";
import { ctaNames } from "./desk";

const props = defineProps<{ shop: Merchant }>();
const emit = defineEmits<{ save: [change: Change]; back: [] }>();
const rebind = ref(false);
const profile = reactive({ ...props.shop.profile });
const brands = computed(() => props.shop.sources.filter(s => s.kind === "brand"));

function submit() {
  const source = brands.value.find(s => s.id === profile.brand_id);
  emit("save", { profile, ...(source && (rebind.value || source.id !== props.shop.profile.brand_id) ? { source_digest: source.digest } : {}) });
}
</script>

<template>
  <form class="sheet" autocomplete="off" @submit.prevent="submit">
    <h2>{{ tx("商家资料") }}</h2>
    <p class="hint">{{ tx("先填店名即可开单。这里的偏好用于新工单，旧工单保留原资料。") }}</p>
    <p v-if="shop.source_changed" class="caution">{{ tx("品牌来源已变动，请核对绑定。") }}</p>
    <div class="fields">
      <label>{{ tx("店名") }} *<input v-model.trim="profile.name" name="name" maxlength="80" required :placeholder="shop.revision ? '' : tx('例如桂花咖啡')" /></label>
      <label>{{ tx("行业") }}<input v-model.trim="profile.industry" name="industry" maxlength="80" /></label>
      <label>{{ tx("目标顾客") }}<input v-model.trim="profile.audience" name="audience" maxlength="500" /></label>
      <label>{{ tx("常用语气") }}<input v-model.trim="profile.tone" name="tone" maxlength="500" /></label>
      <label>{{ tx("引导方式") }}
        <select v-model="profile.cta" name="cta">
          <option v-for="(label, key) in ctaNames" :key="key" :value="key">{{ label }}</option>
        </select>
      </label>
      <label>{{ tx("品牌包") }}
        <select v-model="profile.brand_id" name="brand_id">
          <option value="">{{ tx("暂不关联") }}</option>
          <option v-if="profile.brand_id && !brands.some(b => b.id === profile.brand_id)" :value="profile.brand_id">{{ tx("原引用已不可用") }}</option>
          <option v-for="item in brands" :key="item.id" :value="item.id">{{ item.name }} · {{ item.id }}</option>
        </select>
      </label>
      <label v-if="shop.source_changed && profile.brand_id && profile.brand_id === shop.profile.brand_id && brands.some(b => b.id === profile.brand_id)" class="check col-span-full">
        <input v-model="rebind" type="checkbox" name="rebind" />{{ tx("已核对品牌包，更新引用至当前版本") }}
      </label>
      <label>{{ tx("禁止出现的内容") }}<textarea v-model.trim="profile.forbidden" name="forbidden" rows="3" maxlength="500" /></label>
      <label>{{ tx("素材使用范围") }}<textarea v-model.trim="profile.asset_scope" name="asset_scope" rows="3" maxlength="500" :placeholder="tx('此处仅做备注。授权需在工单内逐份登记。')" /></label>
    </div>
    <footer>
      <button type="submit" data-testid="profile-save" class="primary" :disabled="!profile.name.trim()">{{ tx("保存资料") }}</button>
      <button v-if="shop.revision" type="button" class="muted" @click="emit('back')">{{ tx("取消") }}</button>
    </footer>
  </form>
</template>
