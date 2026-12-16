<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref } from "vue";
import { useRouter } from "vue-router";
import { extractApiError } from "@/api/webApi";
import { createEcomJob, fetchEcomOptions, filesToPayload } from "@/api/ecomApi";
import type { EcomOptions } from "@/types/ecom";

const ACCEPT = ["image/jpeg", "image/png", "image/webp"];
const MAX_BYTES = 10 * 1024 * 1024;

const router = useRouter();
const options = ref<EcomOptions | null>(null);
const error = ref("");
const submitting = ref(false);

const form = reactive({
  title: "",
  details: "",
  price: "",
  price_note: "到手价",
  cta: "点击下方小黄车",
  category: "",
  provider: "",
  budget: 15,
});
const files = ref<{ file: File; url: string }[]>([]);

const maxImages = computed(() => options.value?.max_images ?? 6);
const providers = computed(() => options.value?.video_providers ?? []);
const selectedProvider = computed(() =>
  providers.value.find((p) => p.name === (form.provider || options.value?.default_video_provider)),
);
const canSubmit = computed(
  () => form.title.trim().length > 0 && files.value.length > 0 && !submitting.value && form.budget > 0,
);

onMounted(async () => {
  try {
    options.value = await fetchEcomOptions();
    form.budget = options.value.default_budget_cny;
  } catch (err) {
    error.value = extractApiError(err, "加载选项失败");
  }
});

onBeforeUnmount(() => {
  for (const f of files.value) URL.revokeObjectURL(f.url);
});

function addFiles(list: FileList | null): void {
  error.value = "";
  for (const file of Array.from(list ?? [])) {
    if (files.value.length >= maxImages.value) {
      error.value = `最多 ${maxImages.value} 张商品图`;
      break;
    }
    if (!ACCEPT.includes(file.type)) {
      error.value = `${file.name}：只支持 jpg / png / webp`;
      continue;
    }
    if (file.size > MAX_BYTES) {
      error.value = `${file.name}：图片超过 10MB`;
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
      images: await filesToPayload(files.value.map((f) => f.file)),
    });
    await router.push({ name: "ecom-job", params: { id: job.job_id } });
  } catch (err) {
    error.value = extractApiError(err, "创建失败");
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <div class="max-w-3xl mx-auto space-y-6">
    <div>
      <button type="button" class="text-sm text-neutral-500 hover:text-neutral-800" @click="router.push({ name: 'ecom' })">
        ← 带货视频
      </button>
      <h1 class="text-2xl font-bold text-neutral-900 mt-2">新建带货视频</h1>
    </div>

    <div
      v-if="options?.fake_mode"
      class="rounded-xl bg-amber-50 border border-amber-200 px-4 py-3 text-sm text-amber-800"
    >
      当前是本地假管线模式（WEB_FAKE_PIPELINE），不会调用付费接口，画面和配音都是模拟的。
    </div>
    <div v-if="error" data-testid="ecom-error" class="rounded-xl bg-rose-50 border border-rose-200 px-4 py-3 text-sm text-rose-700">
      {{ error }}
    </div>

    <form class="bg-white border border-neutral-200 rounded-2xl p-6 space-y-5" @submit.prevent="submit">
      <label class="block space-y-1.5">
        <span class="text-sm font-medium text-neutral-800">商品标题 <span class="text-rose-500">*</span></span>
        <input
          v-model="form.title"
          data-testid="ecom-title"
          maxlength="80"
          placeholder="例：冲锋裤男秋冬加绒加厚直筒休闲运动裤"
          class="w-full rounded-lg border border-neutral-300 px-3 py-2 text-sm focus:border-[#0b57d0] focus:outline-none"
        />
      </label>

      <label class="block space-y-1.5">
        <span class="text-sm font-medium text-neutral-800">商品详情 / 卖点</span>
        <textarea
          v-model="form.details"
          rows="4"
          maxlength="2000"
          placeholder="材质、功能、规格、适用人群……只写真实的，脚本不会编造这里没有的卖点"
          class="w-full rounded-lg border border-neutral-300 px-3 py-2 text-sm focus:border-[#0b57d0] focus:outline-none"
        />
      </label>

      <div class="space-y-1.5">
        <span class="text-sm font-medium text-neutral-800">
          商品图 <span class="text-rose-500">*</span>
          <span class="font-normal text-neutral-500">（{{ files.length }}/{{ maxImages }}，jpg / png / webp，单张 ≤ 10MB）</span>
        </span>
        <div class="grid grid-cols-3 sm:grid-cols-6 gap-3">
          <div v-for="(f, i) in files" :key="f.url" class="relative aspect-square rounded-lg overflow-hidden border border-neutral-200">
            <img :src="f.url" :alt="f.file.name" class="w-full h-full object-cover" />
            <button
              type="button"
              class="absolute top-1 right-1 w-6 h-6 rounded-full bg-black/60 text-white text-xs"
              :aria-label="`移除 ${f.file.name}`"
              @click="removeFile(i)"
            >
              ×
            </button>
          </div>
          <label
            v-if="files.length < maxImages"
            class="aspect-square rounded-lg border-2 border-dashed border-neutral-300 hover:border-[#0b57d0] flex items-center justify-center text-sm text-neutral-500 cursor-pointer"
          >
            + 添加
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
        <p class="text-xs text-neutral-500">图上的角标、贴纸、水印会自动识别并抹掉；第一张尽量用最清楚的主图。</p>
      </div>

      <div class="grid grid-cols-2 gap-4">
        <label class="block space-y-1.5">
          <span class="text-sm font-medium text-neutral-800">价格</span>
          <input v-model="form.price" maxlength="20" placeholder="¥89（留空不显示价格牌）" class="w-full rounded-lg border border-neutral-300 px-3 py-2 text-sm" />
        </label>
        <label class="block space-y-1.5">
          <span class="text-sm font-medium text-neutral-800">价格说明</span>
          <input v-model="form.price_note" maxlength="20" placeholder="到手价 / 限时" class="w-full rounded-lg border border-neutral-300 px-3 py-2 text-sm" />
        </label>
        <label class="block space-y-1.5">
          <span class="text-sm font-medium text-neutral-800">结尾引导语</span>
          <input v-model="form.cta" maxlength="20" class="w-full rounded-lg border border-neutral-300 px-3 py-2 text-sm" />
        </label>
        <label class="block space-y-1.5">
          <span class="text-sm font-medium text-neutral-800">品类</span>
          <select v-model="form.category" class="w-full rounded-lg border border-neutral-300 px-3 py-2 text-sm bg-white">
            <option v-for="c in options?.categories ?? []" :key="c.value" :value="c.value">{{ c.label }}</option>
          </select>
        </label>
        <label class="block space-y-1.5">
          <span class="text-sm font-medium text-neutral-800">视频模型</span>
          <select v-model="form.provider" class="w-full rounded-lg border border-neutral-300 px-3 py-2 text-sm bg-white">
            <option value="">默认（{{ options?.default_video_provider }}）</option>
            <option v-for="p in providers" :key="p.name" :value="p.name" :disabled="!p.available">
              {{ p.label }}{{ p.available ? "" : "（未配置密钥）" }}
            </option>
          </select>
          <span v-if="selectedProvider" class="text-xs text-neutral-500">
            约 ¥{{ selectedProvider.cost_cny_per_sec.toFixed(2) }}/秒{{ selectedProvider.price_verified ? "" : "（价格未核实）" }}
          </span>
        </label>
        <label class="block space-y-1.5">
          <span class="text-sm font-medium text-neutral-800">预算上限（元）</span>
          <input
            v-model.number="form.budget"
            type="number"
            min="1"
            :max="options?.max_budget_cny ?? 50"
            step="1"
            data-testid="ecom-budget"
            class="w-full rounded-lg border border-neutral-300 px-3 py-2 text-sm"
          />
          <span class="text-xs text-neutral-500">超出后剩余镜头改用本地运镜，不会超支</span>
        </label>
      </div>

      <div class="flex justify-end">
        <button
          type="submit"
          data-testid="ecom-submit"
          :disabled="!canSubmit"
          class="px-5 py-2.5 rounded-lg bg-[#0b57d0] hover:bg-[#0842a0] disabled:bg-neutral-300 text-white text-sm font-medium"
        >
          {{ submitting ? "提交中..." : "开始生成" }}
        </button>
      </div>
    </form>
  </div>
</template>
