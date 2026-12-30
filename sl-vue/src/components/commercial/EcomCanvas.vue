<script setup lang="ts">
import { computed, ref } from "vue";
import { listOrders, type Order, type Scope } from "@/api/merchant";
import type { EcomJobDetail } from "@/types/ecom";
import { tx } from "@/i18n";
import { problem, sameUser } from "./labels";
import CanvasTransfer from "./CanvasTransfer.vue";

const props = defineProps<{ job: EcomJobDetail; scope: Scope }>();
const orders = ref<Order[]>([]);
const selected = ref("");
const order = computed(() => orders.value.find(o => o.id === selected.value));
const loading = ref(false);
const open = ref(false);
const error = ref("");

async function toggle() {
  if (loading.value) return;
  open.value = !open.value;
  if (!open.value) return;
  loading.value = true;
  selected.value = error.value = "";
  orders.value = [];
  try {
    const data = await listOrders();
    if (!sameUser(data, props.scope) || data.orders.some(o => !sameUser(o, props.scope))) throw Error();
    orders.value = data.orders;
  } catch (err) { error.value = problem(err).message; }
  finally { loading.value = false; }
}
</script>

<template>
  <div class="mb-5 space-y-3 text-sm min-w-0">
    <button type="button" class="border border-gold-700 text-gold-700 px-4 py-2" :disabled="loading"
      :aria-expanded="open" data-testid="job-canvas" @click="toggle">
      {{ open ? tx("收起") : tx("转到画布精修") }}
    </button>
    <template v-if="open">
      <p v-if="error" role="alert" class="text-rose-700">{{ error }}</p>
      <p v-else-if="loading">{{ tx("加载中…") }}</p>
      <div v-else class="flex flex-wrap items-center gap-3">
        <select v-model="selected" class="max-w-full w-full sm:w-96 p-2.5 bg-white border border-neutral-200"
          :aria-label="tx('选择制作工单')" data-testid="canvas-order">
          <option value="">{{ tx("选择制作工单") }}</option>
          <option v-for="o in orders" :key="o.id" :value="o.id">{{ o.fields.product }} · {{ o.id }}</option>
        </select>
        <RouterLink class="underline" to="/merchant">{{ tx("商家空间") }} ↗</RouterLink>
      </div>
      <CanvasTransfer v-if="order" :key="order.id" :order="order" :job="job" />
    </template>
  </div>
</template>
