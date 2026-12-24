<script setup lang="ts">
import { tx, txServer } from "@/i18n";
import { onMounted } from "vue";
import { useRouter } from "vue-router";
import { useStoryboardStore } from "@/stores/storyboard";
import ClipCard from "@/components/clip/ClipCard.vue";

const props = defineProps<{ storyboardId: string }>();
const store = useStoryboardStore();
const router = useRouter();

onMounted(() => {
  store.load(props.storyboardId);
});

function openClip(clipId: string): void {
  router.push({
    name: "clip-detail",
    params: { clipId },
    query: { storyboard: props.storyboardId },
  });
}
</script>

<template>
  <div class="max-w-7xl mx-auto">
    <div class="flex items-center justify-between mb-6">
      <div>
        <h2 class="font-serif text-xl text-slate-100">{{ store.title || storyboardId }}</h2>
        <p class="text-sm text-slate-400 mt-1">{{ tx("{0} 段", [store.clipNodes.length]) }}</p>
        <div class="flex items-center gap-2 mt-3 mb-4 text-sm">
          <span class="px-3 py-1 rounded bg-indigo-600/20 border border-indigo-500/50 text-indigo-200 font-medium">
            {{ tx("网格视图") }}
          </span>
          <router-link
            :to="{ name: 'canvas', params: { storyboardId } }"
            class="px-3 py-1 rounded text-slate-400 hover:bg-slate-800 hover:text-slate-100 border border-transparent"
          >
            {{ tx("画布视图") }}
          </router-link>
        </div>
      </div>
      <div v-if="store.costSummary" class="text-right">
        <div class="text-xs text-slate-400">{{ tx("累计成本") }}</div>
        <div class="text-lg font-semibold text-slate-100">¥{{ store.costSummary.session_total_cny.toFixed(2) }}</div>
        <div class="text-xs text-slate-400">
          {{ tx("重生") }} <span class="text-amber-400">¥{{ store.costSummary.regen_total_cny.toFixed(2) }}</span> {{ tx("· 预计继续 ¥{0}", [store.costSummary.est_remaining_cny.toFixed(2)]) }}
        </div>
      </div>
    </div>

    <div v-if="store.loading" class="text-slate-400">{{ tx("加载中...") }}</div>
    <div v-else-if="store.error" class="text-rose-400">{{ tx("错误：{0}", [store.error]) }}</div>
    <div v-else-if="store.clipNodes.length" class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-4">
      <ClipCard
        v-for="clip in store.clipNodes"
        :key="clip.clip_id"
        :clip="clip"
        size="compact"
        :clickable="true"
        @select="openClip"
      />
    </div>
    <div v-else class="text-slate-400">{{ tx("这个 storyboard 没有 clip 数据。") }}</div>

    <div
      v-if="store.costSummary?.warnings.length"
      class="mt-6 p-3 bg-amber-500/10 border border-amber-500/30 rounded-xl text-sm text-amber-300"
    >
      <div class="font-medium mb-1">{{ tx("成本警告") }}</div>
      <ul class="list-disc list-inside">
        <li v-for="warning in store.costSummary.warnings" :key="warning">{{ txServer(warning) }}</li>
      </ul>
    </div>
  </div>
</template>
