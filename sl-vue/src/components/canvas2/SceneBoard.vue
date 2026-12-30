<script setup lang="ts">
import { tx, txServer } from "@/i18n";
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import type { ProductSubject } from "@/types/web";
import { buildAuthorizedAssetUrl, productImageUrl } from "@/api/webApi";
import { clearPositions, loadPositions, savePositions } from "./canvasGraph";
import { layoutKey, issues, modes, type Snapshot, type Source, type Scene } from "./sceneStudio";

const props = defineProps<{
  pid: string;
  doc: Snapshot;
  products: ProductSubject[];
  locked: boolean;
  demo: boolean;
  selected?: string;
}>();
const emit = defineEmits<{
  connect: [Source, string];
  open: [string, string];
  add: [string];
}>();
const key = layoutKey(props.pid, props.doc.branch_id);
const offsets = ref(loadPositions(key));
const board = ref<HTMLElement>();

const source = ref<Source>();
const scale = ref(1);
const paths = ref<{ id: string; path: string; color: string }[]>([]);
const link = (asset: string) => buildAuthorizedAssetUrl("/api/v1/web/assets/" + asset);
const title = (id: string) => props.products.find((s) => s.id === id)?.title || id;
const outgoing = (scene: Scene): Source => ({ port: "output", source: scene.id, label: txServer(scene.name) + tx(" · 输出") });
const end = (s: Scene): Source => ({ port: "scene_tail", source: s.id, label: txServer(s.name) + tx(" · 尾帧") });
const frame = (k: string): Source => ({ port: "frame", source: k, label: tx("首帧 ") + k.slice(0, 5) });
const tail = (k: string): Source => ({
  port: "tail",
  source: k,
  label: tx("镜 ") + props.doc.shots[k].clip_no + tx(" 尾帧"),
});
const product = (k: string): Source => ({ port: "product", source: k, label: title(k) });
const hasProducts = computed(() => Object.keys(props.doc.subjects).length > 0);
function begin(s: Source, e?: DragEvent) {
  if (props.locked) return;
  source.value = s;
  e?.dataTransfer?.setData("text/plain", s.label);
}
function target(k: string) {
  if (source.value && !props.locked) emit("connect", source.value, k);
  source.value = undefined;
}
function clear() {
  source.value = undefined;
}
watch(() => [props.doc.revision, props.locked], clear);
function move(id: string, e: PointerEvent) {
  if (e.button !== 0 || window.innerWidth < 800) return;
  const node = e.currentTarget as HTMLElement;
  const start = offsets.value[id] || { x: 0, y: 0 };
  const rect = node.closest("article")!.getBoundingClientRect();
  const base = board.value!.getBoundingClientRect();
  node.setPointerCapture(e.pointerId);
  const drag = (ev: PointerEvent) => {
    offsets.value[id] = {
      x: start.x + Math.max(base.left - rect.left, ev.clientX - e.clientX) / scale.value,
      y: start.y + Math.max(base.top - rect.top, ev.clientY - e.clientY) / scale.value,
    };
    void nextTick(draw);
  };
  const finish = () => {
    node.removeEventListener("pointermove", drag);
    node.removeEventListener("pointerup", finish);
    node.removeEventListener("pointercancel", finish);
    if (!props.demo) savePositions(key, offsets.value);
  };
  node.addEventListener("pointermove", drag);
  node.addEventListener("pointerup", finish);
  node.addEventListener("pointercancel", finish);
}
function reset() {
  offsets.value = {};
  scale.value = 1;
  if (!props.demo) clearPositions(key);
  void nextTick(draw);
}
function draw() {
  const root = board.value;
  if (!root) return;
  const bounds = root.getBoundingClientRect();
  const ports = new Map(
    Array.from(root.querySelectorAll<HTMLElement>("[data-port]")).map((el) => [el.dataset.port, el]),
  );
  const lines: typeof paths.value = [];
  function line(from: string, to: string, color: string) {
    const origin = ports.get(from),
      dest = ports.get(to);
    const a = origin?.getBoundingClientRect(),
      b = dest?.getBoundingClientRect();
    if (!a || !b) return;
    const x = (a.right - bounds.left) / scale.value,
      y = (a.top + a.height / 2 - bounds.top) / scale.value;
    const x2 = (b.left - bounds.left) / scale.value,
      y2 = (b.top + b.height / 2 - bounds.top) / scale.value;
    const bend = x2 > x ? Math.max(26, (x2 - x) / 2) : 36;
    let path =
      x2 > x
        ? `M${x},${y} C${x + bend},${y} ${x2 - bend},${y2} ${x2},${y2}`
        : `M${x},${y} C${x + bend},${y} ${x + bend},${(y + y2) / 2} ${(x + x2) / 2},${(y + y2) / 2} S${x2 - bend},${y2} ${x2},${y2}`;
    if (from.startsWith("frame")) {
      const left = (a.left - bounds.left) / scale.value;
      const right = (b.right - bounds.left) / scale.value;
      path = `M${left},${y} Q${right - 12},${y} ${right - 12},${y2 + 14}`;
    } else if (from.startsWith("tail")) {
      const row = dest?.closest(".shot")?.getBoundingClientRect();
      const gap = (row ? row.top - bounds.top : 0) / scale.value;
      const article = dest?.closest("article")?.getBoundingClientRect();
      const bridge =
        origin?.closest("article") === dest?.closest("article") || !article
          ? gap
          : (article.top - bounds.top) / scale.value - 18;
      path = `M${x},${y} h22 V${bridge} H${x2 - 24} V${y2} H${x2}`;
    }
    lines.push({ id: from + ":" + to, path, color });
  }
  for (const scene of props.doc.scenes) {
    if (scene.included !== false) line("out" + scene.id, "final", "#1e1e1e");
    for (const k of scene.members) {
      const item = props.doc.shots[k];
      for (const id of item.refs) line("product" + id, "target" + k, "#767676");
      if (scene.whole && k !== scene.members[0]) continue;
      if (item.source.shot) line("tail" + item.source.shot, "target" + k, "#e06a10");
      if (item.source.frame) line("frame" + item.source.frame, "target" + k, "#d93f72");
    }
  }
  paths.value = lines;
}
let observer: ResizeObserver | undefined;
onMounted(() => {
  draw();
  if (typeof ResizeObserver !== "undefined") {
    observer = new ResizeObserver(draw);
    if (board.value) observer.observe(board.value);
  }
  window.addEventListener("resize", draw);
});
onBeforeUnmount(() => {
  observer?.disconnect();
  window.removeEventListener("resize", draw);
});
watch(
  () => [props.doc, scale.value],
  () => nextTick(draw),
);
function focus(id: string) {
  const el = Array.from(board.value?.querySelectorAll<HTMLElement>("[data-scene]") ?? []).find(
    (n) => n.dataset.scene === id,
  );
  el?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
  el?.focus({ preventScroll: true });
}
defineExpose({ clear, focus, reset });
</script>

<template>
  <div class="viewport" @dragend="clear">
    <div class="tools">
      <template v-if="source">
        <span role="status">{{ tx("从 {0} 连至{1}", [source.label, source.port === "output" ? tx("成片") : tx("镜头输入")]) }}</span>
        <button @click="clear">{{ tx("取消连线") }}</button>
      </template>
      <template v-else>
        <span>{{ locked ? tx("浏览模式") : tx("拖动端口或依次点选来源和目标") }}</span>
        <div class="zoom">
          <button :aria-label="tx('缩小')" @click="scale = Math.max(0.55, scale - 0.1)">−</button>
          {{ Math.round(scale * 100) }}%
          <button :aria-label="tx('放大')" @click="scale = Math.min(1.5, scale + 0.1)">＋</button>
          <button @click="reset">{{ tx("整理") }}</button>
        </div>
      </template>
    </div>
    <div
      ref="board"
      class="board"
      :class="{ products: hasProducts }"
      :style="{ transform: 'scale(' + scale + ')' }"
    >
      <svg aria-hidden="true" class="wires">
        <path v-for="p in paths" :key="p.id" :d="p.path" :stroke="p.color" stroke-width="1.5" fill="none" />
      </svg>
      <div v-if="hasProducts" class="catalog">
        <button
          v-for="(_, id) in doc.subjects"
          :key="id"
          class="product"
          :disabled="locked || !doc.latest[id]"
          :data-port="'product' + id"
          :draggable="!locked"
          @dragstart="begin(product(id), $event)"
          @click="begin(product(id))"
        >
          <img
            v-if="doc.latest[id] && !demo"
            :src="productImageUrl(id, doc.latest[id])"
            alt=""
            draggable="false"
          />
          {{ tx("商品 · {0}", [title(id)]) }}
        </button>
      </div>
      <div class="stack">
        <article
          v-for="(s, i) in doc.scenes"
          :key="s.id"
          :data-scene="s.id"
          tabindex="0"
          :class="{ picked: selected === s.id }"
          @keydown.enter.self="emit('open', s.id, s.members[0])"
          :style="{ '--x': (offsets[s.id]?.x ?? 0) + 'px', '--y': (offsets[s.id]?.y ?? 0) + 'px' }"
        >
          <header>
            <span class="grip" :title="tx('拖动布局')" @pointerdown="move(s.id, $event)">⠿</span>
            <button class="name" @click="emit('open', s.id, s.members[0])">{{ i + 1 }} · {{ txServer(s.name) }}</button>
            <span>{{ tx("{0} 秒", [s.members.reduce((n, k) => n + doc.shots[k].seconds, 0)]) }}</span>
            <button v-if="!locked" class="plus" :aria-label="tx('派生 ') + txServer(s.name)" @click="emit('add', s.id)">
              ＋
            </button>
          </header>
          <div class="status">
            <span>{{ s.whole ? tx("整场") : tx("逐镜") }}</span>
            <span :class="issues(doc, s) ? 'warn' : 'good'">{{ issues(doc, s) || tx("可用") }}</span>
            <span>{{ s.included === false ? tx("未入片") : tx("已入片") }}</span>
          </div>
          <div v-for="k in s.members" :key="k" class="shot">
            <button
              class="port"
              :data-port="'target' + k"
              :disabled="locked"
              :class="{ aim: source && source.port !== 'output' }"
              :aria-label="tx('输入镜 ') + doc.shots[k].clip_no"
              @dragover.prevent
              @drop.prevent="target(k)"
              @click="source ? target(k) : emit('open', s.id, k)"
            >
              {{ tx("输入") }}
            </button>
            <div class="body">
              <button class="text" @click="emit('open', s.id, k)">
                <b>{{ tx("镜 {0} · {1}s", [doc.shots[k].clip_no, doc.shots[k].seconds]) }}</b>
                <span v-if="s.whole"> {{ tx("· 估计窗口") }}</span>
                <span v-else-if="doc.shots[k].selected !== '0'"> · v{{ doc.shots[k].selected }}</span>
                <br />{{ doc.shots[k].visual }}
              </button>
              <small v-if="doc.shots[k].refs.length">{{ doc.shots[k].refs.map(title).join(" · ") }}</small>
              <small v-if="!s.whole && doc.shots[k].source.shot"
                >{{ tx("接镜 {0} 尾帧", [doc.shots[doc.shots[k].source.shot!]?.clip_no]) }}</small
              >
              <div v-if="!s.whole || k === s.members[0]" class="frames">
                <button
                  v-for="(f, id) in doc.shots[k].frames"
                  :key="id"
                  :data-port="'frame' + id"
                  :disabled="locked || doc.unavailable_assets.includes(id)"
                  :class="{ chosen: doc.shots[k].source.frame === id }"
                  :draggable="!locked"
                  @dragstart="begin(frame(id), $event)"
                  @click="begin(frame(id))"
                >
                  <img
                    v-if="!demo && !doc.unavailable_assets.includes(id)"
                    :src="link(id)"
                    alt=""
                    draggable="false"
                  />
                  {{ tx("首帧 {0}", [f.number]) }}
                </button>
              </div>
            </div>
            <button
              v-if="!s.whole"
              :data-port="'tail' + k"
              :disabled="locked || !doc.shots[k].takes[doc.shots[k].selected]?.media"
              class="port tail"
              :draggable="!locked"
              @dragstart="begin(tail(k), $event)"
              @click="begin(tail(k))"
            >
              {{ tx("尾帧") }}
            </button>
          </div>
          <footer>
            <span v-if="!Object.keys(doc.prices[s.id] ?? {}).length">{{ tx("暂无报价") }}</span>
            <span v-else
              >{{ tx("模拟新出") }}
              <span v-for="(v, m) in doc.prices[s.id]" :key="m" class="price"
                >{{ modes[m] }} ¥{{ v?.toFixed(2) }}</span
              ></span
            >
            <button
              :data-port="s.whole ? 'tail' + s.members.at(-1) : undefined"
              :disabled="locked"
              :draggable="!locked"
              @dragstart="begin(end(s), $event)"
              @click="begin(end(s))"
            >
              {{ tx("场尾") }}
            </button>
            <button
              class="port"
              :data-port="'out' + s.id"
              :disabled="locked || s.included !== false"
              :draggable="!locked && s.included === false"
              @dragstart="begin(outgoing(s), $event)"
              @click="begin(outgoing(s))"
            >
              {{ tx("输出") }}
            </button>
          </footer>
        </article>
      </div>
      <div class="cut">
        <button
          data-port="final"
          :disabled="locked"
          :class="{ aim: source?.port === 'output' }"
          @click="target('final')"
          @dragover.prevent
          @drop.prevent="target('final')"
        >
          {{ tx("成片输入") }}
        </button>
        <p>{{ tx("{0} 场", [doc.scenes.filter((s) => s.included !== false).length]) }}</p>
        <p class="warn">{{ issues(doc) }}</p>
        <a v-if="doc.final && !demo" :href="link(doc.final.asset_id)" target="_blank" rel="noopener">{{ tx("播放成片") }}</a>
      </div>
    </div>
  </div>
</template>

<style scoped>
.viewport {
  background: radial-gradient(rgba(30, 30, 30, 0.22) 1px, transparent 1.2px) 0 0 / 22px 22px #ececec;
  overflow: auto;
  min-height: 0;
  position: relative;
}
.tools,
.zoom,
header,
footer,
.status,
.frames,
.shot {
  display: flex;
  align-items: center;
  gap: 8px;
}
.tools {
  position: sticky;
  top: 0;
  left: 0;
  z-index: 4;
  justify-content: space-between;
  padding: 10px 16px;
  background: theme("colors.white / 94%");
  color: theme("colors.neutral.600");
  font-size: 12px;
  border-bottom: 1px solid theme("colors.neutral.200");
}
.tools button,
.cut button {
  color: theme("colors.blue.700");
  padding: 4px;
}
.board {
  display: grid;
  grid-template-columns: 390px 124px;
  align-items: start;
  gap: 68px;
  position: relative;
  width: max-content;
  min-height: 100%;
  transform-origin: top left;
  padding: 28px 44px 120px;
  margin: auto;
}
.products {
  grid-template-columns: 135px 390px 124px;
}
.stack,
.catalog {
  display: grid;
  gap: 42px;
}
.price {
  display: inline-block;
  margin-right: 7px;
}
.wires {
  position: absolute;
  z-index: 1;
  inset: 0;
  width: 100%;
  height: 100%;
  overflow: visible;
  pointer-events: none;
}
article,
.cut,
.product {
  border-radius: 2px;
  background: theme("colors.white");
  border: 1px solid theme("colors.neutral.200");
  position: relative;
}
article {
  transform: translate(var(--x), var(--y));
}
.picked {
  border-color: theme("colors.blue.600");
  box-shadow: 0 0 0 3px rgb(var(--screen) / 0.35);
}
header,
footer,
.status,
.shot,
.cut,
.product {
  padding: 10px 14px;
}
header,
.status,
footer,
small,
.frames {
  font-size: 12px;
  color: theme("colors.neutral.500");
}
.name,
.plus {
  font-size: 15px;
  font-weight: 650;
  color: theme("colors.neutral.950");
}
.name,
footer span {
  flex: 1;
  text-align: left;
  overflow-wrap: anywhere;
}
.grip {
  cursor: move;
  touch-action: none;
  padding: 5px 8px;
}
.plus {
  background: theme("colors.blue.50");
  color: theme("colors.blue.700");
  padding: 3px 8px;
  border-radius: 2px;
}
.status {
  padding-top: 0;
  flex-wrap: wrap;
}
.shot,
footer {
  border-top: 1px solid theme("colors.neutral.100");
}
.body {
  flex: 1;
  min-width: 0;
}
.text,
small {
  display: block;
  text-align: left;
  overflow-wrap: anywhere;
}
.frames {
  flex-wrap: wrap;
}
.frames button {
  display: flex;
  align-items: center;
  gap: 4px;
  border-radius: 2px;
  padding: 2px;
}
.frames img {
  height: 28px;
  width: 22px;
  border-radius: 2px;
  object-fit: cover;
}
.product img {
  width: 100%;
  height: 86px;
  object-fit: contain;
}
.chosen,
.port {
  background: theme("colors.blue.50");
  color: theme("colors.blue.700");
}
.port {
  font-size: 12px;
  border-radius: 2px;
  padding: 6px;
}
.tail {
  color: theme("colors.amber.800");
  background: theme("colors.amber.50");
}
.aim {
  outline: 2px solid theme("colors.blue.600");
}
.warn {
  color: theme("colors.amber.700");
}
.good {
  color: theme("colors.emerald.700");
}
.cut {
  text-align: center;
  color: theme("colors.neutral.600");
  font-size: 13px;
}
a {
  color: theme("colors.blue.700");
}
button:disabled {
  opacity: 0.55;
}
@media (max-width: 799px) {
  .board {
    display: flex;
    flex-direction: column;
    width: 100%;
    padding: 16px;
    gap: 16px;
    transform: none !important;
  }
  .catalog,
  .stack,
  .cut {
    width: 100%;
    gap: 16px;
  }
  .grip,
  .wires,
  .zoom {
    display: none;
  }
  article {
    transform: none;
  }
  .tools {
    flex-wrap: wrap;
  }
}
</style>
