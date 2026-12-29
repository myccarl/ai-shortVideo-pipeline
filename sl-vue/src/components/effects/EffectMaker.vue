<script setup lang="ts">
import { tx, txServer } from "@/i18n";
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { filesToPayload, listProducts } from "@/api/ecomApi";
import { createEffect, type EffectAspect, type EffectCatalog, type EffectJob, type EffectTemplate } from "@/api/effectsApi";
import { buildAuthorizedAssetUrl, extractApiError, fetchCharacterLibrary, listMaterials, productImageUrl } from "@/api/webApi";
import LoopClip from "@/components/home/LoopClip.vue";
import { effectMedia } from "./media";
import PictureSlot from "./PictureSlot.vue";

/** 选好模板后：放图、挑规格、看到价格、确认。again 是照着做的那一条旧作品。 */
const props = defineProps<{ template: EffectTemplate; catalog: EffectCatalog; again?: EffectJob | null }>();
const emit = defineEmits<{ (e: "close"): void; (e: "made", job: EffectJob): void }>();

const dialog = ref<HTMLDialogElement>();
const pictures = ref<(File | null)[]>([null, null]);
const target = ref(0);
const note = ref(props.again?.note ?? "");
const aspect = ref<EffectAspect>(props.again?.aspect_ratio ?? "9:16");
const provider = ref("");
const seconds = ref(props.again?.duration_sec ?? 5);
const confirming = ref(false);
const busy = ref(false);
const error = ref("");

const usable = computed(() => props.catalog.providers.filter((p) => p.available && (p.two_images || !props.template.two_images)));
const chosen = computed(() => usable.value.find((p) => p.name === provider.value));
const lengths = computed(() => Object.keys(chosen.value?.prices ?? {}).map(Number).sort((a, b) => a - b));
const price = computed(() => chosen.value?.prices[String(seconds.value)] ?? null);
const needed = computed(() => (props.template.two_images ? 2 : 1));
const ready = computed(() => price.value !== null && pictures.value.slice(0, needed.value).every(Boolean));
const ratios: { value: EffectAspect; label: string }[] = [
  { value: "9:16", label: tx("竖屏 9:16") }, { value: "1:1", label: tx("方形 1:1") }, { value: "16:9", label: tx("横屏 16:9") },
];

watch(usable, (list) => {
  if (list.some((p) => p.name === provider.value)) return;
  provider.value = [props.again?.provider, props.catalog.default_provider].find((n) => list.some((p) => p.name === n)) ?? list[0]?.name ?? "";
}, { immediate: true });
watch(lengths, (list) => {
  if (list.length && !list.includes(seconds.value)) seconds.value = list.includes(5) ? 5 : list[0];
}, { immediate: true });
// 改了任何会影响价格或画面的东西，都要重新确认
watch([pictures, provider, seconds, aspect, note], () => { confirming.value = false; }, { deep: true });

function put(i: number, file: File | null): void {
  error.value = "";
  pictures.value[i] = file;
  if (file && needed.value === 2) target.value = pictures.value[0] ? 1 : 0;
}

// ── 已有的图：角色、商品、场景道具 ──
const library = ref<{ key: string; name: string; url: string; thumb: string }[]>([]);
async function loadLibrary(): Promise<void> {
  const [cast, goods, things] = await Promise.allSettled([fetchCharacterLibrary(), listProducts(), listMaterials()]);
  const list: typeof library.value = [];
  if (goods.status === "fulfilled") for (const p of goods.value) list.push({ key: p.id, name: p.title, url: productImageUrl(p.id, p.updated_at), thumb: "" });
  if (things.status === "fulfilled") for (const m of things.value) list.push({ key: m.id, name: m.title, url: productImageUrl(m.id, m.updated_at), thumb: "" });
  if (cast.status === "fulfilled") {
    for (const c of cast.value.characters) {
      const face = c.usable ? c.assets.find((a) => a.enabled && a.url) : undefined;
      if (face) list.push({ key: c.key, name: c.builtin ? txServer(c.display_name) : c.display_name, url: buildAuthorizedAssetUrl(face.url!), thumb: buildAuthorizedAssetUrl(`${face.url}?thumb=1`) });
    }
  }
  library.value = list;
}
async function fetchPicture(url: string, name: string): Promise<File> {
  const r = await fetch(url);
  if (!r.ok) throw new Error(tx("读取图片失败"));
  const blob = await r.blob();
  return new File([blob], `${name}.${blob.type.split("/")[1]?.replace("jpeg", "jpg") || "jpg"}`, { type: blob.type || "image/jpeg" });
}
async function useSaved(url: string, i = target.value): Promise<void> {
  try {
    put(i, await fetchPicture(url, `picture-${i + 1}`));
  } catch (e) {
    error.value = extractApiError(e, tx("读取图片失败"));
  }
}
function paste(event: ClipboardEvent): void {
  const file = [...(event.clipboardData?.files ?? [])].find((f) => f.type.startsWith("image/"));
  if (file) put(target.value, file);
}

async function make(): Promise<void> {
  if (!ready.value || busy.value) return;
  if (!confirming.value) {
    confirming.value = true;
    return;
  }
  busy.value = true;
  error.value = "";
  try {
    const images = await filesToPayload(pictures.value.slice(0, needed.value) as File[]);
    emit("made", await createEffect({
      template_id: props.template.id, provider: provider.value, duration_sec: seconds.value, aspect_ratio: aspect.value,
      note: note.value.trim(), images, agreed_cny: price.value!,
    }));
  } catch (e) {
    error.value = extractApiError(e);
    confirming.value = false;
  } finally {
    busy.value = false;
  }
}

onMounted(() => {
  dialog.value?.showModal?.();
  document.addEventListener("paste", paste);
  void loadLibrary();
  props.again?.image_urls.slice(0, needed.value).forEach((url, i) => void useSaved(buildAuthorizedAssetUrl(url), i));
});
onBeforeUnmount(() => document.removeEventListener("paste", paste));
</script>

<template>
  <dialog ref="dialog" class="maker film" :aria-label="txServer(template.title)" data-testid="effect-maker" @cancel.prevent="emit('close')" @click.self="emit('close')">
    <div class="grid h-full grid-cols-1 lg:grid-cols-[minmax(0,5fr)_minmax(0,6fr)]">
      <div class="relative h-[34vh] overflow-hidden bg-neutral-950 lg:h-auto">
        <LoopClip v-bind="effectMedia(template.id)" class="absolute inset-0" />
        <div class="absolute inset-x-0 bottom-0 bg-gradient-to-t from-ink via-ink/70 to-transparent px-6 pb-6 pt-24 lg:px-9 lg:pb-9">
          <h2 class="font-serif text-[34px] font-black leading-tight text-white lg:text-[52px]">{{ txServer(template.title) }}</h2>
          <p class="mt-2 text-slate-200">{{ txServer(template.hint) }}</p>
          <p class="mt-3 text-xs text-slate-400">{{ tx("预览是效果示意，成片由你选的视频模型生成，每次会略有不同。") }}</p>
        </div>
      </div>

      <form class="flex min-h-0 flex-col gap-5 overflow-y-auto p-6 text-white lg:p-9" @submit.prevent="make">
        <div class="flex items-start gap-3">
          <div :class="['grid flex-1 gap-3', needed === 2 ? 'grid-cols-2' : 'grid-cols-1', aspect === '16:9' ? 'max-w-full' : needed === 2 ? 'max-w-[270px]' : 'max-w-[132px]']">
            <PictureSlot
              v-for="i in needed" :key="i" :model-value="pictures[i - 1]" :ratio="aspect.replace(':', ' / ')" :active="needed === 2 && target === i - 1"
              :label="needed === 1 ? tx('放一张图') : i === 1 ? tx('开头的画面') : tx('结尾的画面')" @update:model-value="put(i - 1, $event)" @focus="target = i - 1" @problem="error = $event"
            />
          </div>
          <button type="button" class="ml-auto flex h-10 w-10 shrink-0 items-center justify-center text-xl text-slate-300 hover:text-white" :aria-label="tx('关闭')" @click="emit('close')">✕</button>
        </div>

        <div v-if="library.length">
          <p class="mb-2 text-sm text-slate-300">{{ needed === 2 ? tx("或者从已有的图里选，放进金色框的位置") : tx("或者从已有的图里选") }}</p>
          <div class="saved flex gap-2 overflow-x-auto pb-2" data-testid="effect-library">
            <button v-for="p in library" :key="p.key" type="button" class="h-[76px] w-[57px] shrink-0 overflow-hidden border border-white/15 hover:border-gold-300" :title="p.name" @click="useSaved(p.url)">
              <img :src="p.thumb || p.url" :alt="p.name" loading="lazy" class="h-full w-full object-cover" />
            </button>
          </div>
        </div>

        <div>
          <label for="effect-note" class="text-sm text-slate-300">{{ tx("补充一句（可选）") }}</label>
          <input id="effect-note" v-model="note" maxlength="300" :placeholder="tx('比如：她慢慢转头，对着镜头笑')" class="field mt-2" />
        </div>

        <div class="grid gap-5 sm:grid-cols-2">
          <fieldset>
            <legend class="mb-2 text-sm text-slate-300">{{ tx("画幅") }}</legend>
            <div class="flex">
              <button v-for="r in ratios" :key="r.value" type="button" :aria-pressed="aspect === r.value" class="choice" @click="aspect = r.value">{{ r.label }}</button>
            </div>
          </fieldset>
          <fieldset v-if="lengths.length">
            <legend class="mb-2 text-sm text-slate-300">{{ tx("时长") }}</legend>
            <select v-if="lengths.length > 3" v-model.number="seconds" class="field" :aria-label="tx('时长')">
              <option v-for="s in lengths" :key="s" :value="s">{{ tx("{0} 秒", [s]) }}</option>
            </select>
            <div v-else class="flex">
              <button v-for="s in lengths" :key="s" type="button" :aria-pressed="seconds === s" class="choice" @click="seconds = s">{{ tx("{0} 秒", [s]) }}</button>
            </div>
          </fieldset>
        </div>

        <div v-if="usable.length">
          <label for="effect-model" class="text-sm text-slate-300">{{ tx("视频模型") }}</label>
          <select id="effect-model" v-model="provider" class="field mt-2">
            <option v-for="p in usable" :key="p.name" :value="p.name">{{ txServer(p.label) }}{{ p.price_verified ? "" : tx("（估价）") }}</option>
          </select>
        </div>
        <p v-else class="border-l-2 border-amber-400 pl-3 text-sm leading-6 text-amber-200">{{ template.two_images ? tx("还没有能做转场的视频模型。请管理员配置可灵 3.0 或 Seedance 2.5 的密钥。") : tx("还没有可用的视频模型，请管理员先配置密钥。") }}</p>

        <div class="sticky bottom-0 -mx-6 mt-auto border-t border-white/10 bg-ink px-6 pt-5 lg:-mx-9 lg:px-9">
          <p v-if="error" role="alert" class="mb-3 text-sm text-rose-300" data-testid="effect-error">{{ txServer(error) }}</p>
          <p v-if="confirming" class="mb-3 text-sm text-gold-200">{{ catalog.fake_mode ? tx("现在是本地模拟，不会真的花钱。") : tx("确认后开始生成，按这个价格计入本月用量。") }}</p>
          <div class="flex gap-3 pb-1">
            <button v-if="confirming" type="button" class="border border-white/30 px-6 hover:border-white" :disabled="busy" @click="confirming = false">{{ tx("再改改") }}</button>
            <button type="submit" :disabled="!ready || busy" class="sheen flex-1 bg-gold-300 py-4 text-lg font-semibold text-ink transition-colors hover:bg-gold-200 disabled:bg-slate-700 disabled:text-slate-300" data-testid="effect-make">
              {{ busy ? tx("正在提交…") : price === null ? tx("生成") : confirming ? tx("确认生成 · ¥{0}", [price.toFixed(2)]) : tx("生成 · ¥{0}", [price.toFixed(2)]) }}
            </button>
          </div>
          <p class="pt-3 text-xs leading-5 text-slate-400">{{ tx("用真人照片前，请先取得本人同意。") }}</p>
        </div>
      </form>
    </div>
  </dialog>
</template>

<style scoped>
.maker { width: min(1180px, 100vw); height: min(860px, 100dvh); max-width: none; max-height: none; margin: auto; padding: 0; overflow: hidden; border: 1px solid rgba(255, 255, 255, 0.14); background: theme("colors.ink"); color: #fff; }
.maker::backdrop { background: rgba(2, 4, 9, 0.82); backdrop-filter: blur(10px); }
.maker[open] { animation: open 0.45s cubic-bezier(0.22, 1, 0.36, 1); }
@keyframes open { from { opacity: 0; transform: translateY(28px) scale(0.98); } }
.field { display: block; width: 100%; border: 1px solid rgba(255, 255, 255, 0.22); background: transparent; padding: 11px 13px; color: #fff; }
.field::placeholder { color: theme("colors.slate.400"); }
.field:focus { outline: none; border-color: theme("colors.gold.300"); }
.field option { background: theme("colors.ink"); }
.choice { flex: 1; white-space: nowrap; border: 1px solid rgba(255, 255, 255, 0.22); padding: 10px 6px; font-size: 13px; color: theme("colors.slate.300"); }
.choice + .choice { margin-left: -1px; }
.choice:hover { color: #fff; }
.choice[aria-pressed="true"] { position: relative; border-color: theme("colors.gold.300"); color: #fff; }
.saved { scrollbar-width: thin; scrollbar-color: theme("colors.slate.700") transparent; }
@media (max-width: 1023px) { .maker { overflow-y: auto; } .maker > div { height: auto; } .maker form { overflow: visible; } }
@media (prefers-reduced-motion: reduce) { .maker[open] { animation: none; } }
</style>
