<script setup lang="ts">
import { tx } from "@/i18n";
// 左侧镜头列表：按分组列出；点「分组」后依次点第一镜和最后一镜就成一组
import { computed, ref } from "vue";
import { buildAuthorizedAssetUrl } from "@/api/webApi";
import type { StudioShot } from "@/components/studio/studioTypes";
import { groupOf, inGroup, type ShotGroup } from "./canvasGroups";
import GroupName from "./GroupName.vue";
import { statusDotClass } from "./shotStatus";

const props = defineProps<{ shots: StudioShot[]; groups: ShotGroup[]; selected: number | null; canGroupByPlace: boolean }>();
const emit = defineEmits<{
  (e: "focus", index: number): void;
  (e: "close"): void;
  (e: "group", from: number, to: number): void;
  (e: "group-by-place"): void;
  (e: "toggle" | "remove", id: string): void;
  (e: "rename", id: string, name: string): void;
}>();

const picking = ref(false);
const first = ref<number | null>(null);
const hovered = ref<number | null>(null);
/** 每一行前面要不要先摆组名 */
const rows = computed(() => props.shots.map((shot, i) => {
  const group = groupOf(props.groups, shot.index);
  const opens = !!group && (i === 0 || !inGroup(group, props.shots[i - 1].index));
  return { shot, group, opens, hidden: !!group?.collapsed && !picking.value };
}));
const countOf = (g: ShotGroup) => props.shots.filter((s) => inGroup(g, s.index)).length;
function inRange(index: number): boolean {
  if (!picking.value || first.value == null) return false;
  const end = hovered.value ?? first.value;
  return index >= Math.min(first.value, end) && index <= Math.max(first.value, end);
}
function stop(): void {
  picking.value = false;
  first.value = hovered.value = null;
}
function onRow(index: number): void {
  if (!picking.value) return emit("focus", index);
  if (first.value == null) {
    first.value = hovered.value = index;
    return;
  }
  emit("group", first.value, index);
  stop();
}
</script>

<template>
  <aside class="absolute inset-y-12 left-0 z-20 md:static w-56 shrink-0 border-r border-neutral-200 bg-white flex flex-col min-h-0" data-testid="cv-list" @keydown.esc="stop">
    <div class="flex items-center gap-2 px-3 pt-3 pb-2 text-neutral-900">
      <span class="font-serif text-lg">{{ tx("全部镜头") }}</span>
      <button type="button" class="ml-auto text-xs text-neutral-500 underline-offset-4 hover:text-neutral-900 hover:underline" :aria-pressed="picking" data-testid="cv-group-start" @click="picking ? stop() : (picking = true)">{{ picking ? tx("取消") : tx("分组") }}</button>
      <button type="button" class="text-neutral-500 hover:text-neutral-700" :title="tx('收起')" @click="emit('close')">⟨</button>
    </div>
    <div v-if="picking" class="mx-3 mb-2 border-y border-gold-300 py-2 text-xs leading-5 text-neutral-700" data-testid="cv-group-hint">
      <p role="status">{{ first == null ? tx("点这一组的第一镜") : tx("再点最后一镜；只要一镜就再点它一次") }}</p>
      <button v-if="canGroupByPlace && first == null" type="button" class="mt-1 text-gold-700 underline underline-offset-4" data-testid="cv-group-place" @click="emit('group-by-place'); stop()">{{ groups.length ? tx("按场景重新分组") : tx("按场景自动分组") }}</button>
    </div>
    <div class="flex-1 overflow-y-auto px-2 pb-2 space-y-1">
      <template v-for="{ shot: s, group, opens, hidden } in rows" :key="s.index">
        <div v-if="group && opens" class="group/head flex items-center gap-1.5 border-b border-gold-300 px-1.5 pb-1 pt-3" :data-testid="`cv-list-group-${group.id}`">
          <button type="button" class="w-4 shrink-0 text-[10px] text-neutral-500" :aria-expanded="!group.collapsed" :aria-label="group.collapsed ? tx('展开镜头') : tx('收起')" @click="emit('toggle', group.id)">{{ group.collapsed ? "▸" : "▾" }}</button>
          <GroupName class="flex-1 font-serif text-[15px]" :name="group.name" @rename="emit('rename', group.id, $event)" />
          <span class="shrink-0 text-[11px] tabular-nums text-neutral-500">{{ countOf(group) }}</span>
          <button type="button" class="shrink-0 px-0.5 text-[11px] text-neutral-400 hover:text-neutral-900" :title="tx('只去掉分组，镜头不变')" :aria-label="tx('解散')" @click="emit('remove', group.id)">✕</button>
        </div>
        <button
          v-if="!hidden" type="button" :data-testid="`cv-list-shot-${s.index}`"
          :class="['w-full flex items-center gap-2.5 border-l-[3px] p-1.5 text-left hover:bg-neutral-100',
            inRange(s.index) ? 'border-gold-500 bg-gold-100' : !picking && selected === s.index ? 'border-neutral-900 bg-neutral-100' : 'border-transparent']"
          @mouseenter="hovered = s.index" @focus="hovered = s.index" @click="onRow(s.index)"
        >
          <div class="w-9 h-12 shrink-0 overflow-hidden bg-neutral-200">
            <video v-if="s.thumbUrl" :src="s.thumbUrl" class="w-full h-full object-cover" muted preload="metadata" />
            <img v-else-if="s.raw.first_frame_url" :src="buildAuthorizedAssetUrl(s.raw.first_frame_url)" class="w-full h-full object-cover" alt="" />
          </div>
          <div class="min-w-0">
            <div class="flex flex-wrap items-center gap-1 text-[12px] text-neutral-900">
              <span :class="['w-1.5 h-1.5 rounded-full', statusDotClass(s.status)]" />{{ tx("镜头 {0}", [s.no]) }}
              <span class="text-neutral-500">{{ tx("· {0} 版", [s.versions.length]) }}</span>
              <span v-if="s.raw.subject_stale?.some((i) => !i.startsWith('m_'))" class="px-1.5 rounded bg-amber-100 text-amber-700 text-[10px]">{{ tx("商品旧图") }}</span>
              <span v-if="s.raw.subject_stale?.some((i) => i.startsWith('m_'))" class="px-1.5 rounded bg-amber-100 text-amber-700 text-[10px]">{{ tx("场景道具待更新") }}</span>
              <span v-if="s.raw.character_stale" class="px-1.5 rounded bg-amber-100 text-amber-700 text-[10px]">{{ tx("旧定妆照") }}</span>
              <span v-if="s.raw.chain_stale" class="px-1.5 rounded bg-rose-100 text-rose-600 text-[10px]" :title="tx('上一镜换了版本，这一镜接的还是旧结尾')">{{ tx("接不上") }}</span>
            </div>
            <div class="text-[11px] text-neutral-500 truncate">{{ s.narration }}</div>
          </div>
        </button>
      </template>
    </div>
  </aside>
</template>
