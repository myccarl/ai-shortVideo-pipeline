<script setup lang="ts">
import { tx } from "@/i18n";
// 小地图：整张画布的缩影，金框是现在看到的范围；点或拖就把画面移过去
import { computed, ref } from "vue";
import { useVueFlow } from "@vue-flow/core";
import { mapFrame, type Box } from "./canvasMap";

const props = defineProps<{ flowId: string; selectedId: string | null }>();
const { getNodes, viewport, dimensions, setCenter } = useVueFlow(props.flowId);

const W = 208;
const H = 132;
const FILL: Record<string, string> = {
  section: "fill-gold-300/20 stroke-gold-500", character: "fill-blush-300", subject: "fill-blue-300", material: "fill-emerald-300",
  text: "fill-slate-200", frame: "fill-slate-400", video: "fill-slate-300", final: "fill-gold-300",
};
const boxes = computed(() => getNodes.value
  .filter((n) => n.dimensions.width > 0)
  .map((n) => ({ id: n.id, type: n.type ?? "", x: n.position.x, y: n.position.y, w: n.dimensions.width, h: n.dimensions.height })));
const view = computed<Box>(() => {
  const { x, y, zoom } = viewport.value;
  return { x: -x / zoom, y: -y / zoom, w: dimensions.value.width / zoom, h: dimensions.value.height / zoom };
});
const live = computed(() => mapFrame(boxes.value, W / H));
/** 拖的时候比例尺不动，免得手底下的地图乱跑 */
const held = ref<Box | null>(null);
const frame = computed(() => held.value ?? live.value);

function moveTo(e: PointerEvent): void {
  const r = (e.currentTarget as SVGSVGElement).getBoundingClientRect();
  if (!r.width || !r.height) return;
  const f = frame.value;
  void setCenter(f.x + ((e.clientX - r.left) / r.width) * f.w, f.y + ((e.clientY - r.top) / r.height) * f.h, { zoom: viewport.value.zoom });
}
function start(e: PointerEvent): void {
  if (e.button !== 0) return;
  (e.currentTarget as SVGSVGElement).setPointerCapture?.(e.pointerId);
  held.value = live.value;
  moveTo(e);
}
</script>

<template>
  <svg
    v-if="boxes.length" :width="W" :height="H" :viewBox="`${frame.x} ${frame.y} ${frame.w} ${frame.h}`" role="img" :aria-label="tx('小地图：点一下移到那里')"
    class="film cursor-crosshair touch-none border border-gold-500/50 bg-neutral-950/80" data-testid="cv-map"
    @pointerdown="start" @pointermove="held && moveTo($event)" @pointerup="held = null" @pointercancel="held = null"
  >
    <rect
      v-for="b in boxes" :key="b.id" :x="b.x" :y="b.y" :width="b.w" :height="b.h" vector-effect="non-scaling-stroke"
      :class="[FILL[b.type] ?? 'fill-slate-400', b.id === selectedId ? 'stroke-white' : '']" stroke-width="1"
    />
    <rect :x="view.x" :y="view.y" :width="view.w" :height="view.h" class="fill-gold-300/10 stroke-gold-300" stroke-width="1.5" vector-effect="non-scaling-stroke" data-testid="cv-map-view" />
  </svg>
</template>
