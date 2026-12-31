<script setup lang="ts">
import { tx, txServer } from "@/i18n";
import { computed, onBeforeUnmount, onMounted, reactive, ref } from "vue";
import { RouterLink, useRoute, useRouter } from "vue-router";
import { buildAuthorizedAssetUrl, extractApiError } from "@/api/webApi";
import { createEcomJob, fetchEcomOptions, filesToPayload, listBrandKits, listProducts } from "@/api/ecomApi";
import GuidedSteps from "@/components/ecom/GuidedSteps.vue";
import OfferCardForm from "@/components/ecom/OfferCardForm.vue";
import { DESKTOP_MODE } from "@/desktop/mode";
import { clientFee, editableCard, isCardReady, type BrandKit, type EcomOptions, type EcomProduct } from "@/types/ecom";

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
  seconds: 30,
});
const fee = ref(clientFee());
const estimate = computed(() =>
  options.value?.guided?.estimates[selectedProvider.value?.name ?? ""]?.[String(form.seconds)]);
const money = (value: number) => value.toFixed(2);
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
    form.budget = options.value.guided?.budget_cny ?? options.value.default_budget_cny;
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

function onDrop(event: DragEvent): void {
  if (!product.value) addFiles(event.dataTransfer?.files ?? null);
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
      guided: true,
      target_sec: form.seconds,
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
  <div class="gv max-w-6xl mx-auto space-y-6">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <button type="button" class="min-h-[44px] text-neutral-500 hover:text-neutral-900" @click="router.push({ name: 'ecom' })">
        {{ tx("← 带货视频") }}
      </button>
      <GuidedSteps :at="0" />
    </div>

    <div v-if="options?.fake_mode" class="rounded-[10px] bg-neutral-100 px-4 py-3 text-sm">
      {{ tx("当前是本地假管线模式（WEB_FAKE_PIPELINE），不会调用付费接口，画面和配音都是模拟的。") }}
    </div>
    <div v-if="error" role="alert" data-testid="ecom-error" class="rounded-[10px] bg-rose-50 border border-rose-200 px-4 py-3 text-rose-700">
      {{ error }}
    </div>

    <form class="grid gap-8 lg:grid-cols-[1fr_380px] items-start" @submit.prevent="submit">
      <div class="min-w-0 space-y-8">
        <h1>{{ tx("这条片子，拍哪个商品？") }}</h1>

        <label v-if="products.length" class="gv-field">
          <span>{{ tx("从商品库选") }}</span>
          <select :value="productId" data-testid="ecom-product" class="gv-input" @change="useProduct(($event.target as HTMLSelectElement).value)">
            <option value="">{{ tx("不用，上传新商品图") }}</option>
            <option v-for="p in products" :key="p.id" :value="p.id">{{ p.title }}{{ p.price ? tx("（{0}）", [p.price]) : "" }}</option>
          </select>
        </label>

        <div v-if="product" class="grid grid-cols-2 sm:grid-cols-4 gap-3" data-testid="ecom-product-images">
          <img v-for="u in product.image_urls" :key="u" :src="buildAuthorizedAssetUrl(u)" :alt="tx('商品图')" class="aspect-[3/4] w-full object-cover rounded-[12px] bg-neutral-100" />
        </div>
        <div v-else class="space-y-2" @dragover.prevent @drop.prevent="onDrop">
          <div class="grid grid-cols-2 sm:grid-cols-4 gap-3">
            <div v-for="(f, i) in files" :key="f.url" class="relative aspect-[3/4] rounded-[12px] overflow-hidden bg-neutral-100">
              <img :src="f.url" :alt="f.file.name" class="w-full h-full object-cover" />
              <button type="button" class="absolute top-2 right-2 w-11 h-11 rounded-full bg-white text-xl leading-none" :aria-label="tx('移除 {0}', [f.file.name])" @click="removeFile(i)">×</button>
            </div>
            <label v-if="files.length < maxImages" class="aspect-[3/4] rounded-[12px] border-[1.5px] border-dashed border-neutral-500 hover:border-neutral-900 focus-within:outline focus-within:outline-2 flex flex-col items-center justify-center gap-2 p-3 text-center cursor-pointer">
              <svg aria-hidden="true" width="28" height="28" viewBox="0 0 28 28" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M14 5v18M5 14h18" /></svg>
              <span class="font-semibold">{{ tx("加商品图") }}</span>
              <span class="gv-soft text-sm">{{ tx("拖进来也行") }}</span>
              <input type="file" multiple accept="image/jpeg,image/png,image/webp" class="sr-only" data-testid="ecom-images" @change="onPick" />
            </label>
          </div>
          <p class="gv-soft text-sm">{{ tx("第一张用最清楚的主图，角标和水印会自动抹掉。自己拍的视频，下一步可以换进镜头里。") }}</p>
        </div>

        <div class="grid gap-5 sm:grid-cols-2">
          <label class="gv-field">
            <span>{{ tx("商品名") }}</span>
            <input v-model="form.title" data-testid="ecom-title" maxlength="80" :placeholder="tx('例：冲锋裤男秋冬加绒加厚直筒休闲运动裤')" class="gv-input" />
          </label>
          <label class="gv-field">
            <span>{{ tx("到手价") }}</span>
            <input v-model="form.price" maxlength="20" :placeholder="tx('¥89（留空不显示价格牌）')" class="gv-input" />
          </label>
          <label class="gv-field sm:col-span-2">
            <span>{{ tx("卖点") }}</span>
            <textarea v-model="form.details" rows="3" maxlength="2000" :placeholder="tx('材质、功能、规格、适用人群')" class="gv-input" />
            <span class="gv-soft text-sm !font-normal">{{ tx("只写真实的。这里没写的，片子里不会出现。") }}</span>
          </label>
        </div>

        <details class="border-t border-neutral-300 pt-4">
          <summary class="min-h-[44px] flex items-center cursor-pointer font-semibold">{{ DESKTOP_MODE ? tx("更多设置：模型、上限、品牌") : tx("更多设置：模型、上限、品牌、价格卡") }}</summary>
          <div class="grid gap-4 sm:grid-cols-2 pt-3">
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
          <span class="text-xs text-neutral-500">{{ tx("快到上限时会停下来问你，不会自己超支") }}</span>
        </label>
        <label class="block space-y-1.5 sm:col-span-2">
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
      <!-- the card is drawn with Node, which the desktop app does not carry -->
      <section v-if="!DESKTOP_MODE" class="mt-4 rounded-xl border border-neutral-200 p-4 space-y-4">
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

        </details>
      </div>

      <aside class="rounded-[16px] p-7 flex flex-col gap-6 lg:sticky lg:top-6" data-fill="ai" :aria-label="tx('报价')">
        <fieldset>
          <legend class="font-semibold mb-2.5">{{ tx("片长") }}</legend>
          <div class="flex gap-2">
            <button v-for="n in [15, 30]" :key="n" type="button" :aria-pressed="form.seconds === n" :data-testid="`ecom-seconds-${n}`"
              class="flex-1 min-h-[48px] rounded-[10px] border-[1.5px] border-neutral-900 font-semibold" :class="form.seconds === n ? 'bg-neutral-900 text-white' : 'bg-white'"
              @click="form.seconds = n">{{ tx("{0} 秒", [n]) }}</button>
          </div>
        </fieldset>
        <div>
          <div class="font-semibold">{{ tx("拍完大约花") }}</div>
          <div class="text-[clamp(56px,7vw,84px)] leading-[1.05] tracking-[-0.05em] font-semibold" data-testid="ecom-estimate">{{ estimate ? `¥${money(estimate.total)}` : "—" }}</div>
          <p class="mt-2 text-base">{{ tx("最多花 ¥{0}。快到时会停下来问你。", [form.budget]) }}</p>
        </div>
        <dl class="border-t-[1.5px] border-neutral-900">
          <div class="flex justify-between py-3 border-b border-neutral-900"><dt>{{ tx("AI 拍 {0} 秒", [estimate?.ai_seconds ?? "—"]) }}</dt><dd>{{ estimate ? `¥${money(estimate.ai)}` : "—" }}</dd></div>
          <div class="flex justify-between py-3 border-b border-neutral-900"><dt>{{ tx("实拍和本机做的镜头") }}</dt><dd>¥0</dd></div>
          <div class="flex justify-between py-3 border-b border-neutral-900"><dt>{{ tx("写分镜和配音") }}</dt><dd>{{ estimate ? `¥${money(estimate.other)}` : "—" }}</dd></div>
          <div class="flex items-center justify-between gap-3 pt-3">
            <dt><label for="ecom-fee">{{ tx("客户付你") }}</label></dt>
            <dd class="flex items-center gap-3">
              <input id="ecom-fee" v-model.number="fee" type="number" min="0" inputmode="decimal" class="w-20 min-h-[44px] rounded-[8px] border-[1.5px] border-neutral-900 bg-white px-2 text-right text-base" @change="clientFee(Number(fee) || 0)" />
              <strong v-if="estimate && fee" class="whitespace-nowrap">{{ tx("剩 ¥{0}", [money(fee - estimate.total)]) }}</strong>
            </dd>
          </div>
        </dl>
        <div class="space-y-2.5">
          <button type="submit" data-testid="ecom-submit" :disabled="!canSubmit" class="gv-btn gv-main w-full">
            {{ submitting ? tx("提交中...") : tx("看每一镜和报价") }}
          </button>
          <p class="text-center text-sm">{{ tx("还不会开拍，只花写分镜和配音的几分钱") }}</p>
        </div>
      </aside>
    </form>
  </div>
</template>
