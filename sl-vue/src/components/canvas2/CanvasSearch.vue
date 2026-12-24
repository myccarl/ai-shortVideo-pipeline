<script setup lang="ts">
import { tx } from "@/i18n";
// 画布搜索框：输入就筛，↑↓ 选，回车跳过去
import { computed, nextTick, onMounted, ref, watch } from "vue";
import { FILTERS, searchCanvas, type SearchFilter, type SearchHit, type SearchInput } from "./canvasSearch";

const props = defineProps<{ input: SearchInput }>();
const emit = defineEmits<{ (e: "go", hit: SearchHit): void; (e: "close"): void }>();

const query = ref("");
const filter = ref<SearchFilter | null>(null);
const at = ref(0);
const box = ref<HTMLInputElement>();
const list = ref<HTMLElement>();
onMounted(() => box.value?.focus());

const hits = computed(() => searchCanvas(props.input, query.value, filter.value));
watch([query, filter], () => { at.value = 0; });
/** 只列当下真有镜头的筛选 */
const chips = computed(() => ([["review", tx("待审核")], ["stale", tx("待更新")], ["draft", tx("样片")]] as [SearchFilter, string][])
  .map(([key, label]) => ({ key, label, count: props.input.shots.filter(FILTERS[key]).length }))
  .filter((c) => c.count));
const KINDS: Record<SearchHit["kind"], string> = {
  shot: tx("镜头"), group: tx("分组"), character: tx("人物"), product: tx("商品"), place: tx("场景"), prop: tx("道具"),
};

function onKey(e: KeyboardEvent): void {
  e.stopPropagation();
  if (e.isComposing) return; // 拼音还没选完字
  if (e.key === "Escape") emit("close");
  else if (e.key === "Enter" && e.target === box.value) {
    if (hits.value[at.value]) emit("go", hits.value[at.value]);
  } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    e.preventDefault();
    at.value = Math.max(0, Math.min(hits.value.length - 1, at.value + (e.key === "ArrowDown" ? 1 : -1)));
    void nextTick(() => list.value?.querySelector('[aria-selected="true"]')?.scrollIntoView?.({ block: "nearest" }));
  }
}
</script>

<template>
  <div class="absolute inset-0 z-30 flex justify-center bg-neutral-950/50 px-3 pt-[9vh]" @click.self="emit('close')" @keydown="onKey">
    <section role="dialog" :aria-label="tx('搜索画布')" class="cv-search flex max-h-[62vh] w-full max-w-xl flex-col self-start border-t border-gold-500 bg-white text-neutral-900 shadow-2xl" data-testid="cv-search">
      <div class="flex items-center gap-3 border-b border-neutral-200 px-5">
        <input
          ref="box" v-model="query" type="text" role="combobox" aria-expanded="true" aria-controls="cv-search-list" autocomplete="off"
          :aria-activedescendant="hits[at] ? `cv-hit-${hits[at].id}` : undefined" :aria-label="tx('搜索画布')"
          class="min-w-0 flex-1 bg-transparent py-4 font-serif text-xl outline-none placeholder:text-neutral-400" :placeholder="tx('找一句旁白、一个场景或镜号')" data-testid="cv-search-input"
        />
        <button type="button" class="h-8 w-8 rounded-full text-neutral-500 hover:bg-neutral-100" :aria-label="tx('关闭（Esc）')" @click="emit('close')">✕</button>
      </div>
      <div v-if="chips.length" class="flex flex-wrap gap-2 px-5 pt-3 text-xs">
        <button
          v-for="c in chips" :key="c.key" type="button" :aria-pressed="filter === c.key" :data-testid="`cv-filter-${c.key}`"
          :class="['border px-3 py-1', filter === c.key ? 'border-neutral-900 bg-neutral-900 text-white' : 'border-neutral-200 text-neutral-700 hover:border-gold-500']"
          @click="filter = filter === c.key ? null : c.key; box?.focus()"
        >{{ c.label }} {{ c.count }}</button>
      </div>
      <ul id="cv-search-list" ref="list" role="listbox" :aria-label="tx('搜索结果')" class="min-h-0 flex-1 overflow-y-auto py-2">
        <li
          v-for="(h, i) in hits" :id="`cv-hit-${h.id}`" :key="h.id" role="option" :aria-selected="i === at"
          :class="['flex cursor-pointer items-center gap-3 border-l-[3px] px-5 py-2', i === at ? 'border-gold-500 bg-gold-100' : 'border-transparent']"
          @mousemove="at = i" @click="emit('go', h)"
        >
          <video v-if="h.thumb" :src="h.thumb" class="h-11 w-8 shrink-0 bg-neutral-200 object-cover" muted preload="metadata" />
          <span class="min-w-0 flex-1">
            <span class="block truncate font-serif text-[15px]">{{ h.title }}</span>
            <span class="block truncate text-xs text-neutral-500">{{ h.about }}</span>
          </span>
          <span class="shrink-0 text-[11px] text-neutral-500">{{ KINDS[h.kind] }}</span>
        </li>
      </ul>
      <p v-if="!hits.length" class="px-5 pb-6 text-sm text-neutral-500" role="status">{{ tx("没找到。换个词，或直接输镜号。") }}</p>
    </section>
  </div>
</template>

<style>
.cv-search { animation: appear 0.25s ease-out backwards; }
@media (prefers-reduced-motion: reduce) { .cv-search { animation: none; } }
</style>
