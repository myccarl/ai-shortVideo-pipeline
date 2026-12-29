<script setup lang="ts">
import { tx, txServer } from "@/i18n";
import { computed, onMounted, reactive, ref } from "vue";
import { buildAuthorizedAssetUrl, extractApiError } from "@/api/webApi";
import { createBrandKit, deleteBrandKit, listBrandKits, updateBrandKit, uploadBrandLogo } from "@/api/ecomApi";
import EcomTabs from "@/components/ecom/EcomTabs.vue";
import type { BrandKit, LogoPosition } from "@/types/ecom";

const kits = ref<BrandKit[]>([]);
const positions = ref<{ value: string; label: string }[]>([]);
const activeId = ref<string>(""); // "__new__" = creating
const busy = ref("");
const error = ref("");
const notice = ref("");
const previewBust = ref(0);

const active = computed(() => kits.value.find((k) => k.id === activeId.value) ?? null);
const isNew = computed(() => activeId.value === "__new__");

const form = reactive({
  name: "",
  slogan: "",
  color: "#111111",
  logo_position: "top_right" as LogoPosition,
  logo_scale: 18,
  logo_opacity: 90,
  end_card: true,
  end_card_sec: 2,
  is_default: false,
});

function fill(k: BrandKit | null): void {
  form.name = k?.name ?? "";
  form.slogan = k?.slogan ?? "";
  form.color = k?.color ?? "#111111";
  form.logo_position = k?.logo_position ?? "top_right";
  form.logo_scale = Math.round((k?.logo_scale ?? 0.18) * 100);
  form.logo_opacity = Math.round((k?.logo_opacity ?? 0.9) * 100);
  form.end_card = k?.end_card ?? true;
  form.end_card_sec = k?.end_card_sec ?? 2;
  form.is_default = k?.is_default ?? false;
}

function select(id: string): void {
  activeId.value = id;
  fill(id === "__new__" ? null : (kits.value.find((k) => k.id === id) ?? null));
  error.value = "";
}

async function load(selectId?: string): Promise<void> {
  try {
    const r = await listBrandKits();
    kits.value = r.brand_kits;
    positions.value = r.logo_positions;
    const next = selectId ?? activeId.value;
    select(next && (next === "__new__" || kits.value.some((k) => k.id === next)) ? next : (kits.value[0]?.id ?? "__new__"));
    previewBust.value++;
  } catch (err) {
    error.value = extractApiError(err, tx("加载品牌包失败"));
  }
}

onMounted(() => load());

function payload() {
  return {
    name: form.name.trim(),
    slogan: form.slogan.trim(),
    color: form.color,
    logo_position: form.logo_position,
    logo_scale: form.logo_scale / 100,
    logo_opacity: form.logo_opacity / 100,
    end_card: form.end_card,
    end_card_sec: Number(form.end_card_sec),
    is_default: form.is_default || undefined,
  };
}

async function save(): Promise<void> {
  busy.value = "save";
  error.value = "";
  const creating = isNew.value;
  try {
    const k = creating ? await createBrandKit(payload()) : await updateBrandKit(activeId.value, payload());
    await load(k.id);
    notice.value = creating ? tx("已创建品牌包「{0}」，下一步上传 logo", [k.name]) : tx("已保存");
  } catch (err) {
    error.value = extractApiError(err, tx("保存失败"));
  } finally {
    busy.value = "";
  }
}

async function onLogo(ev: Event): Promise<void> {
  const input = ev.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = "";
  if (!file || !active.value) return;
  busy.value = "logo";
  error.value = "";
  try {
    await uploadBrandLogo(active.value.id, file);
    await load(active.value.id);
    notice.value = tx("logo 已更新");
  } catch (err) {
    error.value = extractApiError(err, tx("上传 logo 失败"));
  } finally {
    busy.value = "";
  }
}

async function remove(k: BrandKit): Promise<void> {
  if (!window.confirm(tx("删除品牌包「{0}」？已经套用过的视频不受影响。", [k.name]))) return;
  busy.value = "delete";
  try {
    await deleteBrandKit(k.id);
    activeId.value = "";
    await load();
  } catch (err) {
    error.value = extractApiError(err, tx("删除失败"));
  } finally {
    busy.value = "";
  }
}

const previewSrc = computed(() =>
  active.value ? buildAuthorizedAssetUrl(`${active.value.preview_url}?v=${active.value.updated_at}-${previewBust.value}`) : "",
);
const inputCls =
  "w-full rounded-lg bg-white border border-neutral-200 px-3 py-2 text-sm text-neutral-900 focus:outline-none focus:border-blue-700";
</script>

<template>
  <div class="max-w-7xl mx-auto space-y-6">
    <EcomTabs active="/ecom/brand" />
    <div>
      <h1 class="font-serif text-[34px] leading-tight text-neutral-900">{{ tx("品牌包") }}</h1>
      <p class="text-sm text-neutral-500 mt-1">
        {{ tx("logo、品牌色和片尾。新建带货视频时选一个品牌包，成片会自动加上 logo 和片尾；默认品牌包会被预先选中。套用在本机完成，不花钱，原片也会保留。") }}
      </p>
    </div>

    <div v-if="error" class="rounded-xl bg-rose-50 border border-rose-200 px-4 py-3 text-sm text-rose-700" data-testid="brand-error">{{ error }}</div>
    <div v-if="notice" class="rounded-xl bg-emerald-50 border border-emerald-200 px-4 py-2 text-xs text-emerald-700" data-testid="brand-notice">{{ notice }}</div>

    <div class="grid grid-cols-1 lg:grid-cols-12 gap-5 items-start">
      <aside class="lg:col-span-3 bg-white border border-neutral-200 rounded-xl p-2 space-y-1">
        <button
          type="button"
          data-testid="brand-new"
          :class="[
            'w-full text-left px-3 py-2 rounded-lg text-sm font-medium',
            isNew ? 'bg-neutral-900 text-white' : 'bg-blue-700/10 text-blue-700 hover:bg-blue-700/20',
          ]"
          @click="select('__new__')"
        >
          {{ tx("+ 新建品牌包") }}
        </button>
        <button
          v-for="k in kits"
          :key="k.id"
          type="button"
          :class="[
            'w-full text-left px-3 py-2 rounded-lg text-sm flex items-center gap-2',
            activeId === k.id ? 'bg-blue-700/25 text-blue-700' : 'text-neutral-700 hover:bg-neutral-100',
          ]"
          @click="select(k.id)"
        >
          <span class="w-3 h-3 rounded-full border border-neutral-300" :style="{ background: k.color }" />
          <span class="font-medium">{{ k.name }}</span>
          <span v-if="k.is_default" class="text-[10px] px-1 rounded bg-emerald-100 text-emerald-700">{{ tx("默认") }}</span>
          <span v-if="!k.has_logo" class="text-[10px] px-1 rounded bg-amber-100 text-amber-700">{{ tx("缺 logo") }}</span>
        </button>
      </aside>

      <section class="lg:col-span-9 grid grid-cols-1 xl:grid-cols-2 gap-5">
        <div class="bg-white border border-neutral-200 rounded-xl p-5 space-y-3" data-testid="brand-form">
          <div class="flex items-center justify-between">
            <h2 class="font-serif text-base text-neutral-900">{{ isNew ? tx("新建品牌包") : active?.name }}</h2>
            <button
              v-if="active"
              type="button"
              class="px-3 py-1.5 rounded-lg text-xs text-rose-700 hover:bg-rose-50 border border-rose-200"
              @click="remove(active)"
            >
              {{ tx("删除") }}
            </button>
          </div>
          <input v-model="form.name" maxlength="40" :class="inputCls" :placeholder="tx('品牌包名称 *，例如：满杯奶茶')" data-testid="brand-name" />

          <div v-if="active" class="flex items-center gap-3 text-xs">
            <div class="w-20 h-12 rounded border border-neutral-200 bg-[repeating-conic-gradient(#eee_0_25%,#fff_0_50%)] bg-[length:12px_12px] flex items-center justify-center overflow-hidden">
              <img v-if="active.has_logo" :src="buildAuthorizedAssetUrl(`${active.logo_url}?v=${active.updated_at}`)" :alt="tx('品牌标识')" class="max-w-full max-h-full" />
              <span v-else class="text-neutral-400">{{ tx("无 logo") }}</span>
            </div>
            <label class="px-3 py-1.5 rounded-lg bg-neutral-100 hover:bg-neutral-200 border border-neutral-200 cursor-pointer">
              {{ busy === "logo" ? tx("上传中...") : active.has_logo ? tx("更换 logo") : tx("上传 logo") }}
              <input type="file" accept="image/png,image/jpeg,image/webp" class="hidden" data-testid="brand-logo" @change="onLogo" />
            </label>
            <span class="text-neutral-400">{{ tx("建议透明底 PNG") }}</span>
          </div>
          <p v-else class="text-xs text-neutral-400">{{ tx("创建后可以上传 logo。") }}</p>

          <div class="grid grid-cols-2 gap-3 text-xs">
            <label class="space-y-1">
              <span class="text-neutral-600">{{ tx("logo 位置") }}</span>
              <select v-model="form.logo_position" :class="inputCls">
                <option v-for="p in positions" :key="p.value" :value="p.value">{{ txServer(p.label) }}</option>
              </select>
            </label>
            <label class="space-y-1">
              <span class="text-neutral-600">{{ tx("品牌色（片尾背景）") }}</span>
              <div class="flex gap-2 items-center">
                <input v-model="form.color" type="color" class="h-9 w-12 rounded border border-neutral-200" data-testid="brand-color" />
                <span class="text-neutral-500">{{ form.color }}</span>
              </div>
            </label>
            <label class="space-y-1">
              <span class="text-neutral-600">{{ tx("logo 大小：画面宽度的 {0}%", [form.logo_scale]) }}</span>
              <input v-model.number="form.logo_scale" type="range" min="8" max="40" class="w-full" />
            </label>
            <label class="space-y-1">
              <span class="text-neutral-600">{{ tx("不透明度：{0}%", [form.logo_opacity]) }}</span>
              <input v-model.number="form.logo_opacity" type="range" min="20" max="100" class="w-full" />
            </label>
          </div>

          <div class="border-t border-neutral-200 pt-3 space-y-2 text-sm">
            <label class="flex items-center gap-2">
              <input v-model="form.end_card" type="checkbox" data-testid="brand-end-card" />
              {{ tx("成片结尾加品牌片尾") }}
            </label>
            <template v-if="form.end_card">
              <input v-model="form.slogan" maxlength="30" :class="inputCls" :placeholder="tx('片尾标语，例如：好喝不贵，天天见')" data-testid="brand-slogan" />
              <label class="block text-xs text-neutral-600">
                {{ tx("片尾时长：{0} 秒", [form.end_card_sec]) }}
                <input v-model.number="form.end_card_sec" type="range" min="1" max="5" step="0.5" class="w-full" />
              </label>
            </template>
          </div>
          <label class="flex items-center gap-2 text-sm">
            <input v-model="form.is_default" type="checkbox" :disabled="active?.is_default" />
            {{ tx("设为默认（新建带货视频时自动选中）") }}
          </label>
          <div class="flex justify-end">
            <button
              type="button"
              :disabled="busy !== '' || !form.name.trim()"
              data-testid="brand-save"
              class="px-4 py-2 rounded-lg bg-neutral-900 hover:bg-blue-700 text-white text-sm disabled:opacity-50"
              @click="save"
            >
              {{ busy === "save" ? tx("保存中...") : isNew ? tx("创建品牌包") : tx("保存修改") }}
            </button>
          </div>
        </div>

        <div v-if="active" class="bg-white border border-neutral-200 rounded-xl p-5 space-y-2">
          <h3 class="font-serif text-sm text-neutral-900">{{ tx("效果预览") }}</h3>
          <p class="text-xs text-neutral-500">{{ tx("左：logo 在画面里的位置；右：片尾。保存后刷新。") }}</p>
          <div class="relative">
            <img :src="previewSrc" :alt="tx('品牌包预览')" class="w-full rounded-lg border border-neutral-200" data-testid="brand-preview" />
            <span class="absolute inset-y-0 left-0 grid w-1/2 place-items-center p-3 text-center text-sm text-neutral-600">
              {{ tx("成片画面") }}
            </span>
            <span v-if="!active.end_card" class="absolute inset-y-0 right-0 grid w-1/2 place-items-center p-3 text-center text-sm text-neutral-500">
              {{ tx("不加片尾") }}
            </span>
          </div>
        </div>
      </section>
    </div>
  </div>
</template>
