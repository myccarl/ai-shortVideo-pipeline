<script setup lang="ts">
import { computed, onMounted, reactive, ref } from "vue";
import { useRouter } from "vue-router";
import { buildAuthorizedAssetUrl, extractApiError } from "@/api/webApi";
import { createProduct, deleteProduct, filesToPayload, listProducts, updateProduct } from "@/api/ecomApi";
import EcomTabs from "@/components/ecom/EcomTabs.vue";
import type { EcomProduct } from "@/types/ecom";

const router = useRouter();
const products = ref<EcomProduct[]>([]);
const loading = ref(false);
const busy = ref("");
const error = ref("");
const notice = ref("");
const editingId = ref<string | null>(null); // "" = new product
const files = ref<File[]>([]);

const form = reactive({ title: "", details: "", price: "", price_note: "", cta: "", category: "" });
const editing = computed(() => products.value.find((p) => p.id === editingId.value) ?? null);
const MAX_IMAGES = 6;

async function load(): Promise<void> {
  loading.value = true;
  try {
    products.value = await listProducts();
    error.value = "";
  } catch (err) {
    error.value = extractApiError(err, "加载商品库失败");
  } finally {
    loading.value = false;
  }
}

onMounted(load);

function open(p: EcomProduct | null): void {
  editingId.value = p ? p.id : "";
  form.title = p?.title ?? "";
  form.details = p?.details ?? "";
  form.price = p?.price ?? "";
  form.price_note = p?.price_note ?? "";
  form.cta = p?.cta ?? "";
  form.category = p?.category ?? "";
  files.value = [];
  error.value = "";
  notice.value = "";
}

function onFiles(ev: Event): void {
  const input = ev.target as HTMLInputElement;
  files.value = Array.from(input.files || []).slice(0, MAX_IMAGES);
  input.value = "";
}

async function save(): Promise<void> {
  busy.value = "save";
  error.value = "";
  try {
    const images = await filesToPayload(files.value);
    if (editing.value) {
      await updateProduct(editing.value.id, { ...form, images });
      notice.value = `已保存「${form.title}」`;
    } else {
      await createProduct({ ...form, images });
      notice.value = `已加入商品库：「${form.title}」`;
    }
    editingId.value = null;
    await load();
  } catch (err) {
    error.value = extractApiError(err, "保存失败");
  } finally {
    busy.value = "";
  }
}

async function remove(p: EcomProduct): Promise<void> {
  if (!window.confirm(`从商品库删除「${p.title}」？已经做好的视频不受影响。`)) return;
  busy.value = p.id;
  try {
    await deleteProduct(p.id);
    if (editingId.value === p.id) editingId.value = null;
    await load();
  } catch (err) {
    error.value = extractApiError(err, "删除失败");
  } finally {
    busy.value = "";
  }
}

const canSave = computed(
  () => !!form.title.trim() && (editingId.value !== "" || files.value.length > 0) && busy.value === "",
);
const inputCls =
  "w-full rounded-lg bg-white border border-neutral-200 px-3 py-2 text-sm text-neutral-900 focus:outline-none focus:border-blue-700";
</script>

<template>
  <div class="max-w-7xl mx-auto space-y-6">
    <EcomTabs active="/ecom/products" />
    <div class="flex flex-wrap items-center justify-between gap-4">
      <div>
        <h1 class="font-serif text-[34px] leading-tight text-neutral-900">商品库</h1>
        <p class="text-sm text-neutral-500 mt-1">商品图和卖点存一次，以后做视频直接选，不用每次重新上传。做好的带货视频也可以一键存进来。</p>
      </div>
      <button
        type="button"
        data-testid="product-new"
        class="px-4 py-2 rounded-lg bg-neutral-900 hover:bg-blue-700 text-white text-sm font-medium"
        @click="open(null)"
      >
        + 添加商品
      </button>
    </div>

    <div v-if="error" class="rounded-xl bg-rose-50 border border-rose-200 px-4 py-3 text-sm text-rose-700" data-testid="product-error">{{ error }}</div>
    <div v-if="notice" class="rounded-xl bg-emerald-50 border border-emerald-200 px-4 py-2 text-xs text-emerald-700">{{ notice }}</div>

    <div v-if="editingId !== null" class="bg-white border border-neutral-200 rounded-xl p-5 space-y-3" data-testid="product-form">
      <h2 class="font-serif text-base text-neutral-900">{{ editing ? `编辑：${editing.title}` : "添加商品" }}</h2>
      <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
        <input v-model="form.title" maxlength="80" :class="inputCls" placeholder="商品标题 *" data-testid="product-title" />
        <div class="grid grid-cols-2 gap-3">
          <input v-model="form.price" maxlength="20" :class="inputCls" placeholder="价格，例如 ¥59.9" />
          <input v-model="form.price_note" maxlength="20" :class="inputCls" placeholder="价格说明，例如 到手价" />
        </div>
      </div>
      <textarea v-model="form.details" rows="3" maxlength="2000" :class="inputCls" placeholder="卖点、材质、规格……（写得越具体，脚本越准）" />
      <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
        <input v-model="form.cta" maxlength="20" :class="inputCls" placeholder="结尾引导，默认「点击下方小黄车」" />
        <select v-model="form.category" :class="inputCls">
          <option value="">品类：自动判断</option>
          <option value="apparel">服装</option>
          <option value="hard_goods">硬货（数码、家居、日用等）</option>
        </select>
      </div>
      <div class="flex flex-wrap items-center gap-3 text-xs">
        <label class="px-3 py-1.5 rounded-lg bg-neutral-100 hover:bg-neutral-200 border border-neutral-200 cursor-pointer">
          {{ editing ? "替换商品图" : "选择商品图 *" }}（最多 {{ MAX_IMAGES }} 张）
          <input type="file" multiple accept="image/png,image/jpeg,image/webp" class="hidden" data-testid="product-files" @change="onFiles" />
        </label>
        <span class="text-neutral-500">
          {{ files.length ? `已选 ${files.length} 张` : editing ? `保留现有 ${editing.image_count} 张` : "还没选图片" }}
        </span>
      </div>
      <div class="flex justify-end gap-2">
        <button type="button" class="px-4 py-2 rounded-lg bg-neutral-100 hover:bg-neutral-200 text-sm" @click="editingId = null">取消</button>
        <button
          type="button"
          :disabled="!canSave"
          data-testid="product-save"
          class="px-4 py-2 rounded-lg bg-neutral-900 hover:bg-blue-700 text-white text-sm disabled:opacity-50"
          @click="save"
        >
          {{ busy === "save" ? "保存中..." : "保存" }}
        </button>
      </div>
    </div>

    <div v-if="loading && !products.length" class="text-sm text-neutral-500">加载中...</div>
    <div v-else-if="!products.length && editingId === null" class="rounded-xl border border-dashed border-neutral-300 p-10 text-center text-sm text-neutral-500">
      商品库是空的。点「添加商品」，或在做好的带货视频页面点「存入商品库」。
    </div>

    <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4" data-testid="product-grid">
      <div v-for="p in products" :key="p.id" class="bg-white border border-neutral-200 rounded-xl overflow-hidden flex flex-col">
        <div class="aspect-square bg-neutral-100">
          <img v-if="p.image_urls[0]" :src="buildAuthorizedAssetUrl(p.image_urls[0])" :alt="p.title" class="w-full h-full object-cover" />
        </div>
        <div class="p-4 space-y-2 flex-1 flex flex-col">
          <div class="flex items-start justify-between gap-2">
            <h3 class="font-serif text-neutral-900 leading-snug">{{ p.title }}</h3>
            <span v-if="p.price" class="text-sm text-rose-600 whitespace-nowrap">{{ p.price }}</span>
          </div>
          <p class="text-xs text-neutral-500 line-clamp-2">{{ p.details }}</p>
          <ul v-if="p.selling_points.length" class="text-[11px] text-neutral-600 list-disc pl-4">
            <li v-for="sp in p.selling_points.slice(0, 3)" :key="sp">{{ sp }}</li>
          </ul>
          <div class="text-[11px] text-neutral-400">{{ p.image_count }} 张图</div>
          <div class="flex gap-2 pt-1 mt-auto text-xs">
            <button
              type="button"
              class="flex-1 px-3 py-1.5 rounded-lg bg-neutral-900 hover:bg-blue-700 text-white"
              data-testid="product-make-video"
              @click="router.push({ name: 'ecom-new', query: { product: p.id } })"
            >
              用它做视频
            </button>
            <button type="button" class="px-3 py-1.5 rounded-lg bg-neutral-100 hover:bg-neutral-200" @click="open(p)">编辑</button>
            <button
              type="button"
              :disabled="busy === p.id"
              class="px-3 py-1.5 rounded-lg text-rose-700 hover:bg-rose-50 border border-rose-200"
              @click="remove(p)"
            >
              删除
            </button>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
