<script setup lang="ts">
import { tx } from "@/i18n";
// 场景和道具的面板：新加一个（上传或从素材库选），或者改图、改名、点选用在哪些镜头。
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from "vue";
import { deleteMaterial, extractApiError, listMaterials, productImageUrl } from "@/api/webApi";
import type { StudioShot } from "@/components/studio/studioTypes";
import type { MaterialDraft, MaterialKind, ProductSubject, WebMaterial } from "@/types/web";

const props = defineProps<{
  /** null = 新加 */
  material: ProductSubject | null;
  /** 已经在画布上的素材 id */
  usedIds: string[];
  shots: StudioShot[];
  submitting: boolean;
}>();
const emit = defineEmits<{
  (e: "save", draft: MaterialDraft): void;
  (e: "remove"): void;
  (e: "focus", index: number): void;
  (e: "close"): void;
}>();

const MAX_IMAGES = 3;
const MAX_PER_PROJECT = 6;
const KINDS: { value: MaterialKind; label: string }[] = [
  { value: "place", label: tx("拍摄场景") },
  { value: "prop", label: tx("道具") },
];
const form = reactive({ kind: "place" as MaterialKind, title: "", appearance: "", shots: [] as number[] });
const files = ref<{ file: File; url: string }[]>([]);
const library = ref<WebMaterial[]>([]);
const problem = ref("");
const confirmingRemove = ref(false);

const linked = computed(() =>
  props.shots.filter((s) => props.material && s.raw.subject_refs?.includes(props.material.id)).map((s) => s.index));
const staleShots = computed(() => props.shots.filter((s) => props.material && s.raw.subject_stale?.includes(props.material.id)));
const choices = computed(() => library.value.filter((m) => m.kind === form.kind && !props.usedIds.includes(m.id)));

function clearFiles(): void {
  for (const f of files.value) URL.revokeObjectURL(f.url);
  files.value = [];
}
watch(
  // 后台刷新项目数据时，没变的内容不能冲掉正在改的草稿
  [() => props.material?.id, () => props.material?.version, () => linked.value.join()],
  () => {
    const m = props.material;
    form.title = m?.title ?? "";
    form.appearance = m?.appearance ?? "";
    form.shots = [...linked.value];
    if (m && m.kind !== "product") form.kind = m.kind;
    confirmingRemove.value = false;
    clearFiles();
  },
  { immediate: true },
);
onBeforeUnmount(clearFiles);
onMounted(async () => {
  if (props.material) return;
  try {
    library.value = await listMaterials();
  } catch (err) {
    problem.value = extractApiError(err, tx("没能读到素材库"));
  }
});

function pickFiles(ev: Event): void {
  const input = ev.target as HTMLInputElement;
  const chosen = Array.from(input.files ?? []);
  input.value = "";
  if (!chosen.length) return;
  clearFiles();
  files.value = chosen.slice(0, MAX_IMAGES).map((file) => ({ file, url: URL.createObjectURL(file) }));
  problem.value = chosen.length > MAX_IMAGES ? tx("最多 {0} 张图片，已保留前 {0} 张", [MAX_IMAGES]) : "";
}
function toggle(index: number): void {
  form.shots = form.shots.includes(index) ? form.shots.filter((i) => i !== index) : [...form.shots, index];
}

const textChanged = computed(() =>
  form.title.trim() !== (props.material?.title ?? "") || form.appearance.trim() !== (props.material?.appearance ?? ""));
const shotsChanged = computed(() => [...form.shots].sort().join() !== [...linked.value].sort().join());
const full = computed(() => !props.material && props.usedIds.length >= MAX_PER_PROJECT);
const canSave = computed(() => !props.submitting && !full.value && !!form.title.trim()
  && (props.material ? textChanged.value || shotsChanged.value || files.value.length > 0 : files.value.length > 0));

function save(): void {
  if (!canSave.value) return;
  emit("save", {
    id: props.material?.id,
    kind: form.kind,
    // 没改的字段不发，免得用旧文字盖掉素材库里的新文字
    text: !props.material || textChanged.value ? { title: form.title.trim(), appearance: form.appearance.trim() } : undefined,
    files: files.value.map((f) => f.file),
    shots: props.material && shotsChanged.value ? [...form.shots].sort((a, b) => a - b) : undefined,
  });
}
const reuse = (m: WebMaterial): void => emit("save", { id: m.id, kind: m.kind, files: [] });

async function forget(m: WebMaterial): Promise<void> {
  if (!window.confirm(tx("从素材库删除「{0}」？已经用上它的项目不受影响。", [m.title]))) return;
  try {
    await deleteMaterial(m.id);
    library.value = library.value.filter((x) => x.id !== m.id);
  } catch (err) {
    problem.value = extractApiError(err, tx("删除失败"));
  }
}
const inputCls = "w-full border-b border-neutral-300 bg-transparent py-1.5 text-[13px] focus:border-gold-500 focus:outline-none";
</script>

<template>
  <section class="cv-panel max-h-[62vh] w-full max-w-[680px] space-y-4 overflow-y-auto p-5 text-sm" data-testid="cv-material-panel">
    <div class="flex flex-wrap items-center gap-x-4 gap-y-2">
      <h2 :class="['truncate font-serif text-xl text-neutral-900', material ? 'min-w-0 flex-1' : 'w-full sm:w-auto']">{{ material ? material.title : tx("添加场景或道具") }}</h2>
      <div v-if="!material" class="flex gap-4 text-[13px]" role="group">
        <button
          v-for="k in KINDS" :key="k.value" type="button" :aria-pressed="form.kind === k.value" :data-testid="`cv-kind-${k.value}`"
          :class="['border-b py-0.5', form.kind === k.value ? 'border-gold-500 text-neutral-900' : 'border-transparent text-neutral-500']"
          @click="form.kind = k.value"
        >{{ k.label }}</button>
      </div>
      <button type="button" class="ml-auto h-7 w-7 shrink-0 rounded-full text-neutral-500 hover:bg-neutral-100" :aria-label="tx('关闭')" @click="emit('close')">✕</button>
    </div>

    <div v-if="material?.stale" class="flex items-center gap-3 bg-amber-100 p-3 text-xs leading-5 text-amber-700">
      <span class="flex-1">{{ tx("素材库里换了内容。改用新的不花钱，已拍好的镜头不会自动重拍。") }}</span>
      <button type="button" class="shrink-0 bg-amber-700 px-3 py-1.5 text-white disabled:opacity-40" :disabled="submitting" data-testid="cv-material-sync" @click="emit('save', { id: material!.id, kind: form.kind, files: [] })">{{ tx("改用新的") }}</button>
    </div>

    <div v-if="!material && !full && choices.length" class="space-y-2">
      <p class="text-xs text-neutral-500">{{ tx("从素材库选") }}</p>
      <div class="flex gap-3 overflow-x-auto pb-1">
        <div v-for="m in choices" :key="m.id" class="group relative w-28 shrink-0">
          <button type="button" class="block w-full text-left disabled:opacity-40" :disabled="submitting" :data-testid="`cv-reuse-${m.id}`" @click="reuse(m)">
            <img :src="productImageUrl(m.id, m.updated_at)" alt="" :class="['h-[63px] w-full bg-neutral-100', m.kind === 'place' ? 'object-cover' : 'object-contain']" />
            <span class="mt-1 block truncate text-xs text-neutral-700" :title="m.title">{{ m.title }}</span>
          </button>
          <button type="button" class="absolute right-1 top-1 h-5 w-5 rounded-full bg-white/90 text-[10px] text-neutral-500 opacity-0 focus:opacity-100 group-hover:opacity-100" :aria-label="tx('从素材库删除「{0}」', [m.title])" @click="forget(m)">✕</button>
        </div>
      </div>
    </div>

    <div class="flex flex-col gap-5 sm:flex-row">
      <label class="group relative block w-full shrink-0 cursor-pointer sm:w-[208px]">
        <input type="file" accept="image/png,image/jpeg,image/webp" multiple class="sr-only" data-testid="cv-material-file" @change="pickFiles" />
        <img
          v-if="files.length || material" :src="files[0]?.url ?? productImageUrl(material!.id, material!.version)" alt=""
          :class="['aspect-video w-full bg-neutral-100', form.kind === 'place' ? 'object-cover' : 'object-contain']"
        />
        <span v-else class="flex aspect-video w-full flex-col items-center justify-center border border-dashed border-neutral-300 text-xs text-neutral-500 group-hover:border-gold-500">
          <span class="font-serif text-2xl text-gold-500">＋</span>{{ tx("上传图片（最多 {0} 张）", [MAX_IMAGES]) }}
        </span>
        <span v-if="files.length || material" class="mt-1.5 block text-xs text-blue-600 underline underline-offset-2">{{ files.length > 1 ? tx("已选 {0} 张，点此重选", [files.length]) : tx("换一张图") }}</span>
      </label>
      <div class="min-w-0 flex-1 space-y-3">
        <label class="block text-xs text-neutral-500">{{ tx("名称") }}
          <input v-model="form.title" maxlength="40" :class="inputCls" :placeholder="form.kind === 'place' ? tx('比如：海边露台') : tx('比如：藤编篮')" data-testid="cv-material-title" />
        </label>
        <label class="block text-xs text-neutral-500">{{ tx("要保持不变的样子（可不填）") }}
          <textarea v-model="form.appearance" rows="2" maxlength="200" :class="[inputCls, 'resize-none']" :placeholder="form.kind === 'place' ? tx('比如：白色石墙，傍晚侧光') : tx('比如：浅棕色，带皮质提手')" />
        </label>
      </div>
    </div>

    <div v-if="material" class="space-y-2 text-xs">
      <p class="text-neutral-500">{{ tx("用在哪些镜头（点选）") }}</p>
      <div class="flex flex-wrap gap-2">
        <button
          v-for="s in shots" :key="s.index" type="button" :aria-pressed="form.shots.includes(s.index)" :data-testid="`cv-material-shot-${s.index}`"
          :class="['border px-2.5 py-1', form.shots.includes(s.index) ? 'border-emerald-600 bg-emerald-50 text-emerald-700' : 'border-neutral-200 text-neutral-500 hover:border-neutral-400']"
          @click="toggle(s.index)"
        >{{ tx("镜头 {0}", [s.no]) }}</button>
      </div>
      <p v-if="staleShots.length" class="text-amber-700">
        {{ tx("还没按新素材拍的镜头：") }}<button v-for="s in staleShots" :key="s.index" type="button" class="mr-2 underline underline-offset-2" @click="emit('focus', s.index)">{{ tx("镜头 {0}", [s.no]) }}</button>
      </p>
    </div>
    <p v-else-if="full" class="text-xs text-amber-700">{{ tx("每个项目最多 {0} 个场景和道具，先移除一个再加。", [MAX_PER_PROJECT]) }}</p>
    <p v-else class="text-xs leading-5 text-neutral-500">{{ tx("只有一个场景时，所有镜头都用它；道具会连到画面描述里提到它的镜头。添加后可以再点选。") }}</p>
    <p v-if="problem" role="alert" class="text-xs text-rose-700">{{ problem }}</p>

    <div class="flex items-center gap-3 text-xs">
      <template v-if="material">
        <button v-if="!confirmingRemove" type="button" class="text-neutral-500 underline underline-offset-2" data-testid="cv-material-remove" @click="confirmingRemove = true">{{ tx("从项目移除") }}</button>
        <template v-else>
          <span class="text-neutral-700">{{ tx("移除后，之后的拍摄不再用它。") }}</span>
          <button type="button" class="text-rose-700 underline underline-offset-2" :disabled="submitting" data-testid="cv-material-remove-confirm" @click="emit('remove')">{{ tx("确认移除") }}</button>
          <button type="button" class="text-neutral-500" @click="confirmingRemove = false">{{ tx("取消") }}</button>
        </template>
      </template>
      <span class="ml-auto hidden text-neutral-500 sm:inline">{{ tx("保存不花钱") }}</span>
      <button type="button" class="bg-neutral-900 px-5 py-2 text-white disabled:opacity-40" :disabled="!canSave" data-testid="cv-material-save" @click="save">{{ material ? tx("保存") : tx("放到画布") }}</button>
    </div>
  </section>
</template>
