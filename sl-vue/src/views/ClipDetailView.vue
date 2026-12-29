<script setup lang="ts">
import { locale, tx } from "@/i18n";
import { hintLabel } from "@/components/clip/hints";
import { computed, onMounted } from "vue";
import { useRoute, useRouter } from "vue-router";
import { useStoryboardStore } from "@/stores/storyboard";
import ClipCard from "@/components/clip/ClipCard.vue";
import ReviewOpsPanel from "@/components/clip/ReviewOpsPanel.vue";

const props = defineProps<{ clipId: string }>();
const store = useStoryboardStore();
const router = useRouter();
const route = useRoute();
const clipLabel = locale === "ru" ? tx("片段") : "clip";

const storyboardId = computed(() => {
  const value = route.query.storyboard;
  return typeof value === "string" ? value : undefined;
});

onMounted(() => {
  if (storyboardId.value && !store.current) {
    store.load(storyboardId.value);
  }
});

const clip = computed(() => store.clipNodes.find((item) => item.clip_id === props.clipId) ?? null);

function handleContinue(): void {
  console.log("[clip-detail] continue", props.clipId);
  alert(tx("继续 clip {0}（真调用留 F3 后续）", [props.clipId]));
}

function handleRegen(payload: { hints: string[]; customNote: string }): void {
  console.log("[clip-detail] regenerate", props.clipId, payload);
  alert(
    tx("重生成 clip {0}\n", [props.clipId]) +
      `${locale === "zh" ? "hints" : tx("修改项")}: ${payload.hints.map(hintLabel).join(", ") || tx("（无）")}\n` +
      tx("备注：{0}\n", [payload.customNote || tx("（无）")]) +
      tx("（真调用留 F3 后续）"),
  );
}

function handleCancel(): void {
  console.log("[clip-detail] cancel", props.clipId);
  alert(tx("取消 clip {0}（真调用留 F3 后续）", [props.clipId]));
}
</script>

<template>
  <div class="max-w-6xl mx-auto">
    <div class="flex items-center justify-between mb-4">
      <button class="text-sm text-slate-400 hover:text-indigo-300" @click="router.back()">{{ tx("← 返回") }}</button>
      <span class="text-sm text-slate-400 font-mono">{{ clipLabel }} {{ clipId }}</span>
    </div>

    <div v-if="!clip" class="text-slate-400">
      {{ tx("clip 未加载。请从网格点击进入（直接打开链接需带 ?storyboard=plan_id）。") }}
    </div>

    <div v-else class="grid grid-cols-1 lg:grid-cols-2 gap-6">
      <ClipCard :clip="clip" size="detail" />
      <div class="space-y-4">
        <ReviewOpsPanel :clip="clip" theme="dark" @continue="handleContinue" @regenerate="handleRegen" @cancel="handleCancel" />

        <div class="border border-slate-800 rounded-xl p-4 bg-slate-900">
          <h3 class="font-serif text-sm text-slate-100 mb-2">{{ tx("依赖关系") }}</h3>
          <div class="text-xs text-slate-300 space-y-1">
            <div :class="{ 'flex flex-wrap gap-x-2': locale === 'ru' }">
              <span class="text-slate-500">{{ tx("上游（首帧来自）：") }}</span>
              <span v-if="clip.dependencies.depends_on.length">{{ clipLabel }} {{ clip.dependencies.depends_on.join("/") }}</span>
              <span v-else>{{ tx("无（首段或链式断裂）") }}</span>
            </div>
            <div :class="{ 'flex flex-wrap gap-x-2': locale === 'ru' }">
              <span class="text-slate-500">{{ tx("下游（重生影响）：") }}</span>
              <span v-if="clip.dependencies.blocking_for.length">{{ clipLabel }} {{ clip.dependencies.blocking_for.join("/") }}</span>
              <span v-else>{{ tx("无（末段）") }}</span>
            </div>
          </div>
          <div
            v-if="clip.dependencies.blocking_for.length"
            class="mt-3 text-xs bg-amber-500/10 border border-amber-500/30 rounded p-2 text-amber-300"
          >
            {{ tx("重生成本段会让 clip {0} 标 dirty。", [clip.dependencies.blocking_for.join("/")]) }}
          </div>
        </div>

        <div class="border border-slate-800 rounded-xl p-4 bg-slate-900">
          <h3 class="font-serif text-sm text-slate-100 mb-2">{{ tx("完整 Prompt") }}</h3>
          <div class="text-xs space-y-2">
            <div>
              <div class="text-slate-500">{{ tx("画面描述") }}</div>
              <div class="text-slate-300 font-mono break-all">{{ clip.text.visual_prompt }}</div>
            </div>
            <div>
              <div class="text-slate-500">{{ tx("可灵视频提示词") }}</div>
              <div class="text-slate-300 font-mono break-all">{{ clip.text.kling_prompt }}</div>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
