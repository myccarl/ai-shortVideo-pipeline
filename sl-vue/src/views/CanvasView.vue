<script setup lang="ts">
import { locale, tx } from "@/i18n";
import { computed, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { VueFlow, useVueFlow, type Edge, type Node } from "@vue-flow/core";
import { useStoryboardStore } from "@/stores/storyboard";
import { useEventsStore } from "@/stores/events";
import ClipFlowNode from "@/components/canvas/ClipFlowNode.vue";
import SessionTimeline from "@/components/canvas/SessionTimeline.vue";
import CostSummaryBar from "@/components/canvas/CostSummaryBar.vue";
import RegenerateDialog from "@/components/RegenerateDialog.vue";
import type { ClipNodeData } from "@/types/clip_node";

const props = defineProps<{ storyboardId: string }>();
const router = useRouter();
const sbStore = useStoryboardStore();
const evStore = useEventsStore();
const highlightedClipIndex = ref<number | null>(null);
const regenDialogOpen = ref(false);
const selectedClip = ref<ClipNodeData | null>(null);
const showTimeline = ref(true);
const jwtToken = ref(import.meta.env.VITE_DEV_JWT || "");

// Vue Flow exposes its live region but hard-codes the keyboard move announcement.
const { ariaLiveMessage } = useVueFlow();
if (locale !== "en") {
  const directions: Record<string, string> = { up: tx("向上"), down: tx("向下"), left: tx("向左"), right: tx("向右") };
  watch(ariaLiveMessage, message => {
    const move = /^Moved selected node (up|down|left|right)\. New position, x: (-?\d+), y: (-?\d+)$/.exec(message);
    if (move) ariaLiveMessage.value = tx("节点{0}移动，坐标 {1}, {2}", [directions[move[1]], move[2], move[3]]);
  }, { flush: "sync" });
}

onMounted(async () => {
  await sbStore.load(props.storyboardId);
  await evStore.load(props.storyboardId);
});

const NODE_SPACING_X = 320;
const NODE_Y = 0;

const nodes = computed<Node[]>(() =>
  sbStore.clipNodes.map((clip, index) => ({
    id: clip.clip_id,
    type: "clipNode",
    domAttributes: { "aria-roledescription": tx("画布节点"), "aria-describedby": "clip-node-help" },
    position: { x: index * NODE_SPACING_X, y: NODE_Y },
    data: {
      clip,
      highlighted: highlightedClipIndex.value != null && clip.seq === highlightedClipIndex.value,
    },
  })),
);

const edges = computed<Edge[]>(() => {
  const clips = sbStore.clipNodes;
  const out: Edge[] = [];
  for (let index = 0; index < clips.length - 1; index += 1) {
    const source = clips[index];
    const target = clips[index + 1];
    if (!target.dependencies.chain_from_tail) continue;
    const dirty = source.review.status === "dirty" || source.review.status === "failed";
    out.push({
      id: `e_${source.clip_id}_${target.clip_id}`,
      source: source.clip_id,
      target: target.clip_id,
      ariaLabel: tx("连线：{0} → {1}", [tx("镜头 {0}", [source.seq]), tx("镜头 {0}", [target.seq])]),
      type: "smoothstep",
      domAttributes: { "aria-roledescription": tx("连线"), "aria-describedby": "clip-edge-help" },
      animated: dirty,
      style: dirty
        ? { stroke: "#dc2626", strokeWidth: 2, strokeDasharray: "6 4" }
        : { stroke: "#a8a29e", strokeWidth: 2 },
      label: dirty ? tx("dirty 传播") : "",
    });
  }
  return out;
});

function handleNodeSelect(clipId: string): void {
  router.push({
    name: "clip-detail",
    params: { clipId },
    query: { storyboard: props.storyboardId },
  });
}

function handleTimelineSelectClip(clipIndex: number): void {
  highlightedClipIndex.value = clipIndex;
}

function openRegenerateDialog(clip: ClipNodeData): void {
  selectedClip.value = clip;
  regenDialogOpen.value = true;
}

async function handleRegenerateCompleted(result: unknown): Promise<void> {
  const payload = result as { clip_id?: string; dirty_clip_ids?: string[] } | null;
  if (payload?.clip_id) {
    await sbStore.refreshClip(payload.clip_id);
  }
  for (const dirtyId of payload?.dirty_clip_ids ?? []) {
    sbStore.markDirty(dirtyId);
  }
}
</script>

<template>
  <div class="flex flex-col h-[calc(100vh-3.5rem)]">
    <span hidden id="clip-node-help">{{ tx("按回车或空格键选择，方向键移动节点，Delete 删除，Esc 取消选择。") }}</span>
    <span hidden id="clip-edge-help">{{ tx("按回车或空格键选择，Delete 删除，Esc 取消选择。") }}</span>
    <CostSummaryBar :summary="sbStore.costSummary" :storyboard-title="sbStore.title" />

    <div class="flex items-center justify-between gap-2 px-4 sm:px-6 py-2 bg-slate-900/90 border-b border-slate-800 text-sm">
      <div class="flex items-center gap-2">
        <router-link :to="{ name: 'grid', params: { storyboardId } }" class="px-3 py-1 rounded text-slate-400 hover:bg-slate-800 hover:text-slate-100">
          {{ tx("网格视图") }}
        </router-link>
        <span class="px-3 py-1 rounded bg-indigo-600/20 border border-indigo-500/50 text-indigo-200 font-medium">{{ tx("画布视图") }}</span>
      </div>
      <button
        type="button"
        data-testid="toggle-timeline-btn"
        class="px-2.5 py-1 rounded text-xs bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700"
        @click="showTimeline = !showTimeline"
      >
        {{ showTimeline ? tx("收起审核轨迹") : tx("展开审核轨迹") }}
      </button>
    </div>

    <div class="flex-1 flex flex-col lg:flex-row overflow-hidden min-h-0">
      <div class="flex-1 min-h-[280px] bg-slate-950 relative">
        <div v-if="sbStore.loading" class="absolute inset-0 flex items-center justify-center text-slate-400">{{ tx("加载中...") }}</div>
        <div v-else-if="sbStore.error" class="absolute inset-0 flex items-center justify-center text-rose-400">
          {{ tx("错误：{0}", [sbStore.error]) }}
        </div>
        <VueFlow
          v-else
          :nodes="nodes"
          :edges="edges"
          :default-viewport="{ x: 40, y: 80, zoom: 0.85 }"
          :min-zoom="0.3"
          :max-zoom="1.5"
          fit-view-on-init
          class="h-full"
          @node-click="(event) => handleNodeSelect(event.node.id)"
        >
          <template #node-clipNode="slotProps">
            <ClipFlowNode v-bind="slotProps" @select="handleNodeSelect" @regenerate="openRegenerateDialog" />
          </template>
        </VueFlow>
      </div>

      <SessionTimeline
        v-if="showTimeline"
        :events="evStore.events"
        :loading="evStore.loading"
        :highlighted-clip-index="highlightedClipIndex"
        @select-clip="handleTimelineSelectClip"
      />
    </div>

    <RegenerateDialog
      :open="regenDialogOpen"
      :clip="selectedClip"
      :token="jwtToken"
      @close="regenDialogOpen = false"
      @completed="handleRegenerateCompleted"
    />
  </div>
</template>

<style scoped>
:deep(.vue-flow__edge-text) {
  font-size: 10px;
  fill: theme("colors.rose.600");
}
</style>
