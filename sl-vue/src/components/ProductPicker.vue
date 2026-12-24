<script setup lang="ts">
import { tx } from "@/i18n";
import { onMounted, ref } from "vue";
import { RouterLink } from "vue-router";
import { listProducts } from "@/api/ecomApi";
import { productImageUrl } from "@/api/webApi";
import type { EcomProduct } from "@/types/ecom";

const ids = defineModel<string[]>({ required: true });
const products = ref<EcomProduct[]>([]);
const loading = ref(false);
const failed = ref(false);
async function load(): Promise<void> {
  loading.value = true;
  failed.value = false;
  try {
    products.value = await listProducts();
  } catch {
    failed.value = true;
  } finally {
    loading.value = false;
  }
}
onMounted(load);
</script>

<template>
  <div class="space-y-2" data-testid="product-picker">
    <div class="flex items-center gap-2">
      <span class="text-sm font-medium text-neutral-800">{{ tx("带上商品（可选）") }}</span>
      <span class="text-xs text-neutral-500">{{ ids.length }} / 3</span>
      <RouterLink class="ml-auto text-xs text-blue-700 hover:underline" to="/ecom/products">{{ tx("管理商品库") }}</RouterLink>
    </div>
    <p v-if="loading" class="text-xs text-neutral-500">{{ tx("正在读取商品库…") }}</p>
    <button v-else-if="failed" type="button" class="text-xs text-amber-700" @click="load">{{ tx("没能读到商品，点此重试") }}</button>
    <p v-else-if="!products.length" class="text-xs text-neutral-500">{{ tx("还没有商品。可以先去商品库添加，也可以直接创建项目。") }}</p>
    <template v-else>
      <div class="grid gap-2 sm:grid-cols-3 max-h-44 overflow-y-auto">
        <label
          v-for="p in products" :key="p.id"
          :class="['flex items-center gap-2 rounded-xl border p-2 min-w-0 text-xs', ids.includes(p.id) ? 'border-blue-600 bg-blue-50' : 'border-neutral-200', ids.length >= 3 && !ids.includes(p.id) ? 'opacity-50' : 'cursor-pointer']"
        >
          <input v-model="ids" :value="p.id" type="checkbox" class="accent-blue-700" :disabled="ids.length >= 3 && !ids.includes(p.id)" />
          <img class="w-10 h-10 rounded-lg object-cover" :src="productImageUrl(p.id, p.updated_at)" alt="" />
          <span class="truncate" :title="p.title">{{ p.title }}</span>
        </label>
      </div>
      <p class="text-[12px] text-neutral-500">{{ tx("只选一个，所有镜头默认用它。选多个，请在画布里给每个镜头勾选商品。") }}</p>
    </template>
    <button v-if="ids.length" type="button" class="text-xs text-neutral-500 hover:underline" @click="ids = []">{{ tx("清空选择") }}</button>
  </div>
</template>
