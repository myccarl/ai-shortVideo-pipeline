<script setup lang="ts">
import { tx, txServer } from "@/i18n";
// 多图合成：选主角、商品、场景、道具和已有的首帧，合成这一镜的开场画面。原图都保留，按张计费。
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { buildAuthorizedAssetUrl, productImageUrl, projectCharacterUrl } from "@/api/webApi";
import SaveMaterial from "./SaveMaterial.vue";
import type { StudioShot } from "@/components/studio/studioTypes";
import type { PictureRef, ProductSubject, ProjectCharacter } from "@/types/web";

const props = defineProps<{
  projectId: string;
  shot: StudioShot;
  shots: StudioShot[];
  character: ProjectCharacter | null;
  subjects: ProductSubject[];
  offer: { max_refs: number; cost_cny: number };
  vertical: boolean;
  submitting: boolean;
  error?: string | null;
}>();
const emit = defineEmits<{
  (e: "compose", index: number, refs: PictureRef[], note: string): void;
  (e: "use", index: number, n: number): void;
  (e: "close"): void;
}>();

interface Picture { key: string; ref: PictureRef; url: string; title: string; frame?: boolean }
const groups = computed<{ title: string; items: Picture[] }[]>(() => {
  const subject = (s: ProductSubject): Picture => ({
    key: `s:${s.id}`, ref: { type: "subject", id: s.id }, url: productImageUrl(s.id, s.version), title: s.title,
  });
  const lead = props.character;
  return [
    { title: tx("主角"), items: lead?.has_image ? [{ key: "lead", ref: { type: "character" } as const, url: projectCharacterUrl(props.projectId, "used", lead.version), title: lead.title }] : [] },
    { title: tx("商品"), items: props.subjects.filter((s) => s.kind === "product").map(subject) },
    { title: tx("场景和道具"), items: props.subjects.filter((s) => s.kind !== "product").map(subject) },
    {
      title: tx("各镜头的首帧"),
      items: props.shots.flatMap((s) => (s.raw.frame_options ?? []).map((f) => ({
        key: `f:${s.index}:${f.n}`, ref: { type: "frame", shot: s.index, n: f.n } as const,
        url: buildAuthorizedAssetUrl(f.url), title: tx("镜头 {0} · #{1}", [s.no, f.n]), frame: true,
      }))),
    },
  ].filter((g) => g.items.length);
});
const pictures = computed(() => new Map(groups.value.flatMap((g) => g.items).map((p) => [p.key, p])));

// 先替用户选好：主角，加上这一镜本来就要出现的商品、场景和道具
const keys = ref<string[]>(
  ["lead", ...(props.shot.raw.subject_refs ?? []).map((id) => `s:${id}`)].filter((k) => pictures.value.has(k)).slice(0, props.offer.max_refs),
);
const chosen = computed(() => keys.value.flatMap((k) => pictures.value.get(k) ?? []));
const full = computed(() => chosen.value.length >= props.offer.max_refs);
const note = ref("");
const confirming = ref(false);
/** 0 = 正在选图 */
const resultN = ref(0);
const result = computed(() => props.shot.raw.frame_options?.find((f) => f.n === resultN.value) ?? null);
const willReshoot = computed(() => props.shot.isReviewing || !!props.shot.raw.reshootable);

function toggle(p: Picture): void {
  resultN.value = 0;
  if (keys.value.includes(p.key)) keys.value = keys.value.filter((k) => k !== p.key);
  else if (!full.value) keys.value = [...keys.value, p.key];
}
watch([keys, note, () => props.offer.cost_cny], () => { confirming.value = false; });

const flash = ref(0);
watch(() => Math.max(0, ...(props.shot.raw.frame_options ?? []).map((f) => f.n)), (n, old) => {
  if (n <= old || props.shot.raw.frame_options?.find((f) => f.n === n)?.origin?.type !== "compose") return;
  resultN.value = n;
  flash.value += 1;
});

function compose(): void {
  if (chosen.value.length < 2 || props.submitting) return;
  if (!confirming.value) {
    confirming.value = true;
    return;
  }
  confirming.value = false;
  resultN.value = 0;
  emit("compose", props.shot.index, chosen.value.map((p) => p.ref), note.value.trim());
}
function onKey(e: KeyboardEvent): void {
  if (e.key !== "Escape") return;
  e.stopPropagation();
  emit("close");
}
onMounted(() => window.addEventListener("keydown", onKey, true));
onUnmounted(() => window.removeEventListener("keydown", onKey, true));
</script>

<template>
  <section class="satin-navy absolute inset-0 z-30 flex flex-col overflow-y-auto text-slate-200 md:overflow-hidden" role="dialog" :aria-label="tx('多图合成')" data-testid="cv-compose-studio">
    <header class="flex shrink-0 items-baseline gap-4 px-5 pb-3 pt-5 md:px-10 md:pt-7">
      <h2 class="font-serif text-3xl tracking-wide text-white">{{ tx("镜头 {0} · 合成首帧", [shot.no]) }}</h2>
      <p class="hidden text-[13px] text-slate-300 lg:block">{{ tx("把人、商品和场景，放进同一个画面。") }}</p>
      <button type="button" class="ml-auto h-8 w-8 self-center rounded-full text-white hover:bg-white/10" :aria-label="tx('关闭（Esc）')" @click="emit('close')">✕</button>
    </header>

    <div class="flex min-h-0 flex-1 flex-col gap-6 px-5 pb-6 md:flex-row md:gap-10 md:px-10">
      <!-- 台面：选中的图，或合成的结果 -->
      <div class="flex min-w-0 flex-1 flex-col items-center gap-4 md:min-h-0">
        <div :class="['cv-stage w-full shrink-0 md:h-auto md:min-h-0 md:flex-1', vertical ? 'h-[46vh]' : 'h-[56vw]']">
          <div class="relative overflow-hidden border border-gold-500/70 bg-neutral-950" :style="{ aspectRatio: vertical ? '9 / 16' : '16 / 9', width: `min(100cqw, 100cqh * ${vertical ? 9 / 16 : 16 / 9})` }">
            <img v-if="result" :src="buildAuthorizedAssetUrl(result.url)" :alt="tx('首帧 #') + result.n" class="h-full w-full object-contain" data-testid="cv-compose-result" />
            <TransitionGroup v-else-if="chosen.length" tag="div" name="cv-piece" class="grid h-full w-full gap-px" :style="{ gridTemplateColumns: `repeat(${chosen.length > (vertical ? 3 : 2) ? (chosen.length > 6 && !vertical ? 4 : 2) : vertical ? 1 : chosen.length}, minmax(0, 1fr))`, gridAutoRows: 'minmax(0, 1fr)' }" data-testid="cv-compose-pieces">
              <figure v-for="(p, i) in chosen" :key="p.key" class="relative min-h-0 overflow-hidden bg-neutral-900">
                <img :src="p.url" :alt="p.title" class="h-full w-full object-cover" draggable="false" />
                <figcaption class="absolute inset-x-0 bottom-0 flex items-baseline gap-2 film bg-gradient-to-t from-black/75 to-transparent px-3 pb-2 pt-6 text-xs text-white">
                  <span class="font-serif text-base text-gold-200">{{ tx("图{0}", [i + 1]) }}</span><span class="truncate">{{ p.title }}</span>
                </figcaption>
              </figure>
            </TransitionGroup>
            <p v-else class="flex h-full items-center justify-center px-8 text-center text-[13px] leading-6">{{ tx("从旁边选图，选中的会摆在这里。") }}</p>
            <span v-if="submitting" class="cv-developing" />
            <span v-if="flash" :key="flash" class="cv-shutter" />
          </div>
        </div>
        <p class="shrink-0 text-center text-[13px]" aria-live="polite">
          <template v-if="result">
            <span class="font-serif text-lg text-gold-200">#{{ result.n }}</span> · {{ tx("由 {0} 张图合成", [result.origin?.type === "compose" ? result.origin.refs.length : 0]) }}
            <button type="button" class="ml-3 underline underline-offset-4 hover:text-white" data-testid="cv-compose-back" @click="resultN = 0">{{ tx("回到选图") }}</button>
          </template>
          <template v-else>{{ tx("已选 {0} 张，最多 {1} 张", [chosen.length, offer.max_refs]) }}</template>
        </p>
      </div>

      <aside class="flex shrink-0 flex-col gap-5 text-[13px] md:min-h-0 md:w-[380px]">
        <p v-if="error" role="alert" class="border-l-2 border-rose-400 pl-3 text-rose-200">{{ txServer(error) }}</p>
        <div class="space-y-5 md:min-h-0 md:flex-1 md:overflow-y-auto md:pr-2">
          <div v-for="g in groups" :key="g.title">
            <p class="mb-2 font-serif text-lg text-white">{{ g.title }}</p>
            <div class="grid grid-cols-4 gap-2.5">
              <button
                v-for="p in g.items" :key="p.key" type="button" :aria-pressed="keys.includes(p.key)" :aria-label="p.title" :title="p.title"
                :disabled="submitting || (full && !keys.includes(p.key))" :data-testid="`cv-compose-pick-${p.key}`"
                :class="['group relative border p-[3px] text-left transition-colors disabled:opacity-40', keys.includes(p.key) ? 'border-gold-300' : 'border-white/15 hover:border-white/50']" @click="toggle(p)"
              >
                <img :src="p.url" alt="" :class="['w-full object-cover', p.frame ? (vertical ? 'aspect-[9/16]' : 'aspect-video') : 'aspect-square']" loading="lazy" draggable="false" />
                <span v-if="keys.includes(p.key)" class="absolute left-[3px] top-[3px] bg-gold-300 px-1.5 text-[11px] text-neutral-950">{{ keys.indexOf(p.key) + 1 }}</span>
                <span class="block truncate px-0.5 pt-1 text-[11px]">{{ p.title }}</span>
              </button>
            </div>
          </div>
          <p v-if="pictures.size < 2" class="leading-6 text-amber-200">{{ tx("图还不够。先在画布上加商品、场景或道具，或者从视频里截一帧。") }}</p>
        </div>

        <div class="shrink-0 space-y-3 border-t border-white/15 pt-4">
          <template v-if="result">
            <button type="button" :disabled="submitting" class="sheen w-full bg-gold-300 py-3 text-neutral-950 disabled:opacity-40" data-testid="cv-compose-use" @click="emit('use', shot.index, result.n)">
              {{ willReshoot ? tx("用它当首帧，去重拍镜头 {0}", [shot.no]) : tx("用它当镜头 {0} 的首帧", [shot.no]) }}
            </button>
            <SaveMaterial :key="result.n" :index="shot.index" :n="result.n" :submitting="submitting" />
          </template>
          <template v-else>
            <label class="block font-serif text-lg text-white" for="cv-compose-note">{{ tx("怎么摆？") }}</label>
            <textarea
              id="cv-compose-note" v-model="note" rows="3" maxlength="300" :placeholder="tx('可不填。比如：图1 坐在窗边，把图2 递向镜头')"
              class="w-full resize-none border border-white/20 bg-white/5 px-3 py-2 text-white placeholder:text-slate-400 focus:border-gold-300 focus:outline-none" data-testid="cv-compose-note"
            />
            <div class="flex items-center gap-3">
              <button
                type="button" :disabled="submitting || chosen.length < 2" data-testid="cv-compose-make"
                :class="['flex-1 py-3 disabled:opacity-40', confirming ? 'bg-rose-600 text-white' : 'sheen bg-gold-300 text-neutral-950']" @click="compose"
              >{{ submitting ? tx("正在处理…") : confirming ? tx("确认合成 · 约 ¥{0}", [offer.cost_cny.toFixed(2)]) : tx("合成一张 · 约 ¥{0}", [offer.cost_cny.toFixed(2)]) }}</button>
              <button v-if="confirming" type="button" class="text-slate-300" @click="confirming = false">{{ tx("取消") }}</button>
            </div>
            <p class="text-xs text-slate-300">{{ chosen.length < 2 ? tx("至少选 2 张图。") : tx("镜头的画面描述会一起带上，原来的图都保留。") }}</p>
          </template>
        </div>
      </aside>
    </div>
  </section>
</template>

<style>
.cv-piece-enter-active { transition: opacity 0.5s, transform 0.7s cubic-bezier(0.22, 1, 0.36, 1); }
.cv-piece-enter-from { opacity: 0; transform: scale(1.06); }
.cv-piece-move { transition: transform 0.5s cubic-bezier(0.22, 1, 0.36, 1); }
@media (prefers-reduced-motion: reduce) { .cv-piece-enter-active, .cv-piece-move { transition: none; } }
</style>
