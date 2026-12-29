<script setup lang="ts">
import { tx, txServer } from "@/i18n";
import { computed, onBeforeUnmount, onMounted, reactive, ref } from "vue";
import { RouterLink, useRoute, useRouter } from "vue-router";
import { buildAuthorizedAssetUrl, extractApiError } from "@/api/webApi";
import { createEcomJob, fetchEcomOptions, filesToPayload, listBrandKits, listProducts } from "@/api/ecomApi";
import OfferCardForm from "@/components/ecom/OfferCardForm.vue";
import { editableCard, isCardReady, type BrandKit, type EcomOptions, type EcomProduct } from "@/types/ecom";

const ACCEPT = ["image/jpeg", "image/png", "image/webp"];
const MAX_BYTES = 10 * 1024 * 1024;

const router = useRouter();
const route = useRoute();
const options = ref<EcomOptions | null>(null);
const products = ref<EcomProduct[]>([]);
const productId = ref("");
const brandKits = ref<BrandKit[]>([]);
const brandKitId = ref("");
const error = ref("");
const submitting = ref(false);

const form = reactive({
  title: "",
  details: "",
  price: "",
  price_note: tx("到手价"),
  cta: tx("点击下方小黄车"),
  category: "",
  provider: "",
  budget: 15,
});
const withCard = ref(false);
const card = ref(editableCard());
const cardBlocked = computed(() => options.value?.offer_card?.unavailable ?? "");

/** 打开时带入上面已填的价格和引导语，之后各改各的 */
function toggleCard(on: boolean): void {
  withCard.value = on;
  if (!on) return;
  const top = editableCard({ price: form.price, note: form.price_note, cta: form.cta });
  card.value.price ||= top.price;
  card.value.note ||= top.note;
  card.value.cta ||= top.cta;
}
const files = ref<{ file: File; url: string }[]>([]);

const maxImages = computed(() => options.value?.max_images ?? 6);
const providers = computed(() => options.value?.video_providers ?? []);
const defaultProvider = computed(() => providers.value.find((p) => p.name === options.value?.default_video_provider));
const selectedProvider = computed(() =>
  form.provider ? providers.value.find((p) => p.name === form.provider) : defaultProvider.value,
);
const product = computed(() => products.value.find((p) => p.id === productId.value) ?? null);
const canSubmit = computed(
  () =>
    form.title.trim().length > 0 &&
    (files.value.length > 0 || !!product.value) &&
    !submitting.value &&
    (!withCard.value || isCardReady(card.value)) &&
    form.budget > 0,
);

function useProduct(id: string): void {
  productId.value = id;
  const p = products.value.find((x) => x.id === id);
  if (!p) return;
  for (const f of files.value) URL.revokeObjectURL(f.url);
  files.value = [];
  form.title = p.title;
  form.details = p.details;
  form.price = p.price;
  form.price_note = p.price_note;
  form.cta = p.cta || form.cta;
  form.category = p.category;
}

onMounted(async () => {
  try {
    options.value = await fetchEcomOptions();
    form.budget = options.value.default_budget_cny;
  } catch (err) {
    error.value = extractApiError(err, tx("加载选项失败"));
  }
  // 商品库和品牌包是可选的：加载失败不影响直接上传图片做视频
  try {
    products.value = await listProducts();
    const wanted = String(route.query.product || "");
    if (wanted && products.value.some((p) => p.id === wanted)) useProduct(wanted);
  } catch {
    products.value = [];
  }
  try {
    brandKits.value = (await listBrandKits()).brand_kits;
    brandKitId.value = brandKits.value.find((k) => k.is_default)?.id ?? "";
  } catch {
    brandKits.value = [];
  }
});

onBeforeUnmount(() => {
  for (const f of files.value) URL.revokeObjectURL(f.url);
});

function addFiles(list: FileList | null): void {
  error.value = "";
  for (const file of Array.from(list ?? [])) {
    if (files.value.length >= maxImages.value) {
      error.value = tx("最多 {0} 张商品图", [maxImages.value]);
      break;
    }
    if (!ACCEPT.includes(file.type)) {
      error.value = tx("{0}：只支持 jpg / png / webp", [file.name]);
      continue;
    }
    if (file.size > MAX_BYTES) {
      error.value = tx("{0}：图片超过 10MB", [file.name]);
      continue;
    }
    files.value.push({ file, url: URL.createObjectURL(file) });
  }
}

function onPick(event: Event): void {
  const input = event.target as HTMLInputElement;
  addFiles(input.files);
  input.value = "";
}

function removeFile(index: number): void {
  const [removed] = files.value.splice(index, 1);
  if (removed) URL.revokeObjectURL(removed.url);
}

async function submit(): Promise<void> {
  if (!canSubmit.value) return;
  submitting.value = true;
  error.value = "";
  try {
    const job = await createEcomJob({
      title: form.title.trim(),
      details: form.details.trim(),
      price: form.price.trim(),
      price_note: form.price_note.trim(),
      cta: form.cta.trim(),
      category: form.category,
      provider: form.provider || null,
      budget_cny: Number(form.budget),
      images: product.value ? [] : await filesToPayload(files.value.map((f) => f.file)),
      product_id: product.value?.id ?? null,
      brand_kit_id: brandKitId.value || null,
      offer_card: withCard.value ? card.value : null,
    });
    await router.push({ name: "ecom-job", params: { id: job.job_id } });
  } catch (err) {
    error.value = extractApiError(err, tx("创建失败"));
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <div class="max-w-3xl mx-auto space-y-6">
    <div>
      <button type="button" class="text-sm text-neutral-500 hover:text-neutral-800" @click="router.push({ name: 'ecom' })">
        {{ tx("← 带货视频") }}
      </button>
      <h1 class="font-serif text-[34px] leading-tight text-neutral-900 mt-2">{{ tx("新建带货视频") }}</h1>
    </div>

    <div
      v-if="options?.fake_mode"
      class="rounded-xl bg-amber-50 border border-amber-200 px-4 py-3 text-sm text-amber-800"
    >
      {{ tx("当前是本地假管线模式（WEB_FAKE_PIPELINE），不会调用付费接口，画面和配音都是模拟的。") }}
    </div>
    <div v-if="error" data-testid="ecom-error" class="rounded-xl bg-rose-50 border border-rose-200 px-4 py-3 text-sm text-rose-700">
      {{ error }}
    </div>

    <form class="bg-white border border-neutral-200 rounded-2xl p-6 space-y-5" @submit.prevent="submit">
      <label v-if="products.length" class="block space-y-1.5">
        <span class="text-sm font-medium text-neutral-800">{{ tx("从商品库选") }}</span>
        <select
          :value="productId"
          data-testid="ecom-product"
          class="w-full rounded-lg border border-neutral-300 px-3 py-2 text-sm bg-white"
          @change="useProduct(($event.target as HTMLSelectElement).value)"
        >
          <option value="">{{ tx("不用，上传新商品图") }}</option>
          <option v-for="p in products" :key="p.id" :value="p.id">{{ p.title }}{{ p.price ? tx("（{0}）", [p.price]) : "" }}</option>
        </select>
      </label>

      <label class="block space-y-1.5">
        <span class="text-sm font-medium text-neutral-800">{{ tx("商品标题") }} <span class="text-rose-500">*</span></span>
        <input
          v-model="form.title"
          data-testid="ecom-title"
          maxlength="80"
          :placeholder="tx('例：冲锋裤男秋冬加绒加厚直筒休闲运动裤')"
          class="w-full rounded-lg border border-neutral-300 px-3 py-2 text-sm focus:border-blue-700 focus:outline-none"
        />
      </label>

      <label class="block space-y-1.5">
        <span class="text-sm font-medium text-neutral-800">{{ tx("商品详情 / 卖点") }}</span>
        <textarea
          v-model="form.details"
          rows="4"
          maxlength="2000"
          :placeholder="tx('材质、功能、规格、适用人群……只写真实的，脚本不会编造这里没有的卖点')"
          class="w-full rounded-lg border border-neutral-300 px-3 py-2 text-sm focus:border-blue-700 focus:outline-none"
        />
      </label>

      <div v-if="product" class="space-y-1.5" data-testid="ecom-product-images">
        <span class="text-sm font-medium text-neutral-800">{{ tx("商品图（来自商品库，{0} 张）", [product.image_count]) }}</span>
        <div class="grid grid-cols-3 sm:grid-cols-6 gap-3">
          <div v-for="u in product.image_urls" :key="u" class="aspect-square rounded-lg overflow-hidden border border-neutral-200">
            <img :src="buildAuthorizedAssetUrl(u)" alt="" class="w-full h-full object-cover" />
          </div>
        </div>
      </div>
      <div v-else class="space-y-1.5">
        <span class="text-sm font-medium text-neutral-800">
          {{ tx("商品图") }} <span class="text-rose-500">*</span>
          <span class="font-normal text-neutral-500">{{ tx("（{0}/{1}，jpg / png / webp，单张 ≤ 10MB）", [files.length, maxImages]) }}</span>
        </span>
        <div class="grid grid-cols-3 sm:grid-cols-6 gap-3">
          <div v-for="(f, i) in files" :key="f.url" class="relative aspect-square rounded-lg overflow-hidden border border-neutral-200">
            <img :src="f.url" :alt="f.file.name" class="w-full h-full object-cover" />
            <button
              type="button"
              class="absolute top-1 right-1 w-6 h-6 rounded-full film bg-black/60 text-white text-xs"
              :aria-label="tx('移除 {0}', [f.file.name])"
              @click="removeFile(i)"
            >
              ×
            </button>
          </div>
          <label
            v-if="files.length < maxImages"
            class="aspect-square rounded-lg border-2 border-dashed border-neutral-300 hover:border-blue-700 flex items-center justify-center text-sm text-neutral-500 cursor-pointer"
          >
            {{ tx("+ 添加") }}
            <input
              type="file"
              multiple
              accept="image/jpeg,image/png,image/webp"
              class="hidden"
              data-testid="ecom-images"
              @change="onPick"
            />
          </label>
        </div>
        <p class="text-xs text-neutral-500">{{ tx("图上的角标、贴纸、水印会自动识别并抹掉；第一张尽量用最清楚的主图。") }}</p>
      </div>

      <div class="grid grid-cols-2 gap-4">
        <label class="block space-y-1.5">
          <span class="text-sm font-medium text-neutral-800">{{ tx("价格") }}</span>
          <input v-model="form.price" maxlength="20" :placeholder="tx('¥89（留空不显示价格牌）')" class="w-full rounded-lg border border-neutral-300 px-3 py-2 text-sm" />
        </label>
        <label class="block space-y-1.5">
          <span class="text-sm font-medium text-neutral-800">{{ tx("价格说明") }}</span>
          <input v-model="form.price_note" maxlength="20" :placeholder="tx('到手价 / 限时')" class="w-full rounded-lg border border-neutral-300 px-3 py-2 text-sm" />
        </label>
        <label class="block space-y-1.5">
          <span class="text-sm font-medium text-neutral-800">{{ tx("结尾引导语") }}</span>
          <input v-model="form.cta" maxlength="20" class="w-full rounded-lg border border-neutral-300 px-3 py-2 text-sm" />
        </label>
        <label class="block space-y-1.5">
          <span class="text-sm font-medium text-neutral-800">{{ tx("品类") }}</span>
          <select v-model="form.category" class="w-full rounded-lg border border-neutral-300 px-3 py-2 text-sm bg-white">
            <option v-for="c in options?.categories ?? []" :key="c.value" :value="c.value">{{ txServer(c.label) }}</option>
          </select>
        </label>
        <label class="block space-y-1.5">
          <span class="text-sm font-medium text-neutral-800">{{ tx("视频模型") }}</span>
          <select v-model="form.provider" class="w-full rounded-lg border border-neutral-300 px-3 py-2 text-sm bg-white">
            <option value="">{{ tx("默认（{0}）", [txServer(defaultProvider?.label || options?.default_video_provider || "")]) }}</option>
            <option v-for="p in providers" :key="p.name" :value="p.name" :disabled="!p.available">
              {{ txServer(p.label) }}{{ p.available ? "" : tx("（未配置密钥）") }}
            </option>
          </select>
          <span v-if="selectedProvider" class="text-xs text-neutral-500">
            {{ tx("约 ¥{0}/秒{1}", [selectedProvider.cost_cny_per_sec.toFixed(2), selectedProvider.price_verified ? "" : tx("（价格未核实）")]) }}
          </span>
        </label>
        <label class="block space-y-1.5">
          <span class="text-sm font-medium text-neutral-800">{{ tx("预算上限（元）") }}</span>
          <input
            v-model.number="form.budget"
            type="number"
            min="1"
            :max="options?.max_budget_cny ?? 50"
            step="1"
            data-testid="ecom-budget"
            class="w-full rounded-lg border border-neutral-300 px-3 py-2 text-sm"
          />
          <span class="text-xs text-neutral-500">{{ tx("超出后剩余镜头改用本地运镜，不会超支") }}</span>
        </label>
        <label class="block space-y-1.5 col-span-2">
          <span class="text-sm font-medium text-neutral-800">{{ tx("品牌包") }}</span>
          <select v-model="brandKitId" data-testid="ecom-brand" class="w-full rounded-lg border border-neutral-300 px-3 py-2 text-sm bg-white">
            <option value="">{{ tx("不加品牌包") }}</option>
            <option v-for="k in brandKits" :key="k.id" :value="k.id">{{ k.name }}{{ k.is_default ? tx("（默认）") : "" }}</option>
          </select>
          <span class="text-xs text-neutral-500">
            {{ tx("成片后自动加 logo 和片尾（本机处理，不额外花钱）。") }}<RouterLink to="/ecom/brand" class="text-blue-700 hover:underline">{{ tx("管理品牌包") }}</RouterLink>
          </span>
        </label>
      </div>

      <section class="rounded-xl border border-neutral-200 p-4 space-y-4">
        <label class="flex items-start gap-3" :class="cardBlocked ? 'opacity-60' : 'cursor-pointer'">
          <input
            type="checkbox"
            :checked="withCard"
            :disabled="!options || !!cardBlocked"
            data-testid="offer-toggle"
            class="mt-1 accent-neutral-900"
            @change="toggleCard(($event.target as HTMLInputElement).checked)"
          />
          <span class="space-y-0.5">
            <span class="block text-sm font-medium text-neutral-800">{{ tx("结尾加卖点价格卡") }}</span>
            <span class="block text-xs text-neutral-500">
              {{ cardBlocked ? txServer(cardBlocked) : tx("成片后接 5 秒动效：商品亮相、卖点逐条出现、价格滚动。本机渲染，约多等半分钟到几分钟，不额外花钱。") }}
            </span>
          </span>
        </label>
        <OfferCardForm v-if="withCard" v-model="card" :title="form.title" :details="form.details" :film-price="form.price" />
        <p v-if="withCard && !isCardReady(card)" class="text-xs text-neutral-500">{{ tx("至少写一条卖点和价格，才能开始生成。") }}</p>
      </section>

      <div class="flex justify-end">
        <button
          type="submit"
          data-testid="ecom-submit"
          :disabled="!canSubmit"
          class="px-5 py-2.5 rounded-lg bg-neutral-900 hover:bg-blue-700 disabled:bg-neutral-200 disabled:text-neutral-500 text-white text-sm font-medium"
        >
          {{ submitting ? tx("提交中...") : tx("开始生成") }}
        </button>
      </div>
    </form>
  </div>
</template>
