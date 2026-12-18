<script setup lang="ts">
// 画布底部浮动面板：选中某个镜头的节点后，在这里改文案、按预设重拍、挑版本。
// 规则和工作台一致：没生成的镜头可以改文案；只有正在审核的镜头能重拍 / 换版本 / 通过。
import { computed, reactive, ref, watch } from "vue";
import { QUICK_HINTS, type StudioShot } from "@/components/studio/studioTypes";
import { formatClipStatus, shotNarrationLimit, type UpdateShotPayload } from "@/types/web";

const props = defineProps<{
  shot: StudioShot;
  /** 选中的视频版本号（选中的是文案 / 首帧节点时为 null） */
  versionN: number | null;
  durations: number[];
  charsPerSec: number;
  submitting: boolean;
}>();

const emit = defineEmits<{
  (e: "save", payload: UpdateShotPayload): void;
  (e: "regenerate", note: string): void;
  (e: "continue"): void;
  (e: "use-version", n: number): void;
  (e: "close"): void;
}>();

const visualOf = (s: StudioShot): string => s.raw.kling_prompt || s.raw.image_prompt || s.scene;

const draft = reactive({ narration: "", visual: "", duration: 5 });
const note = ref("");
const confirming = ref(false);

watch(
  () => [props.shot.index, props.shot.narration, visualOf(props.shot), props.shot.duration] as const,
  () => {
    draft.narration = props.shot.narration;
    draft.visual = visualOf(props.shot);
    draft.duration = props.shot.duration;
  },
  { immediate: true },
);
watch(
  () => props.shot.index,
  () => {
    note.value = "";
    confirming.value = false;
  },
);

const editable = computed(() => props.shot.raw.editable);
const reviewing = computed(() => props.shot.isReviewing);
const limit = computed(() => shotNarrationLimit(draft.duration, props.charsPerSec));
const narrationLen = computed(() => draft.narration.replace(/\s+/g, "").length);
const dirty = computed(
  () => draft.narration !== props.shot.narration || draft.visual !== visualOf(props.shot) || draft.duration !== props.shot.duration,
);
const viewedVersion = computed(() => props.shot.versions.find((v) => v.n === props.versionN) ?? null);
const canUseVersion = computed(() => reviewing.value && !!viewedVersion.value && viewedVersion.value.n !== props.shot.currentVersion);
const cost = computed(() => props.shot.raw.estimated_cost_cny || 0);

function applyHint(h: string): void {
  if (editable.value) {
    draft.visual = draft.visual ? `${draft.visual}，${h}` : h;
  } else {
    note.value = note.value ? `${note.value}，${h}` : h;
  }
}

function save(): void {
  if (!dirty.value || narrationLen.value > limit.value) return;
  emit("save", { narration: draft.narration, visual_prompt: draft.visual, duration_sec: draft.duration });
}

function regenerate(): void {
  if (!note.value.trim()) return;
  if (!confirming.value) {
    confirming.value = true;
    return;
  }
  confirming.value = false;
  emit("regenerate", note.value.trim());
  note.value = "";
}
</script>

<template>
  <div
    class="w-[min(680px,calc(100vw-2rem))] rounded-2xl bg-white/95 backdrop-blur border border-black/10 shadow-[0_12px_40px_rgba(0,0,0,0.12)] p-3.5 space-y-2.5"
    data-testid="cv-panel"
    @keydown.stop
  >
    <div class="flex items-center gap-2 text-xs text-neutral-500">
      <span class="text-sm font-semibold text-neutral-800">镜头 {{ shot.no }}</span>
      <span>{{ formatClipStatus(shot.status) }}</span>
      <span v-if="viewedVersion">· 查看 v{{ viewedVersion.n }}<template v-if="viewedVersion.n === shot.currentVersion">（当前）</template></span>
      <button type="button" class="ml-auto w-7 h-7 rounded-full hover:bg-black/5" title="关闭（Esc）" @click="emit('close')">✕</button>
    </div>

    <!-- 还没生成：直接改文案，不花钱 -->
    <template v-if="editable">
      <div class="grid grid-cols-2 gap-3">
        <label class="block">
          <span class="text-[11px] text-neutral-500">旁白 <span :class="narrationLen > limit ? 'text-rose-600' : ''">{{ narrationLen }}/{{ limit }}</span></span>
          <textarea v-model="draft.narration" rows="3" class="mt-1 w-full rounded-xl border border-neutral-200 px-3 py-2 text-[13px] resize-none focus:outline-none focus:border-[#0b57d0]" data-testid="cv-narration" />
        </label>
        <label class="block">
          <span class="text-[11px] text-neutral-500">画面描述</span>
          <textarea v-model="draft.visual" rows="3" class="mt-1 w-full rounded-xl border border-neutral-200 px-3 py-2 text-[13px] resize-none focus:outline-none focus:border-[#0b57d0]" data-testid="cv-visual" />
        </label>
      </div>
    </template>

    <!-- 审核中：说一句话重拍 -->
    <template v-else-if="reviewing">
      <textarea
        v-model="note"
        rows="2"
        placeholder="想怎么改？例如：人物近一点，光线暖一点"
        class="w-full rounded-xl border border-neutral-200 px-3 py-2 text-[13px] resize-none focus:outline-none focus:border-[#0b57d0]"
        data-testid="cv-note"
      />
    </template>

    <p v-else class="text-[13px] text-neutral-500 leading-5">
      <template v-if="shot.status === 'locked' || shot.status === 'done'">这个镜头已通过锁定。目前只能重拍正在审核的镜头，锁定后单独重拍会在后续版本支持。</template>
      <template v-else>这个镜头正在排队生成，轮到它审核时可以在这里重拍。</template>
    </p>

    <div v-if="editable || reviewing" class="flex gap-1.5 overflow-x-auto pb-0.5 [scrollbar-width:thin]">
      <button
        v-for="h in QUICK_HINTS"
        :key="h"
        type="button"
        class="shrink-0 px-2.5 py-1 rounded-full bg-neutral-100 hover:bg-neutral-200 text-[12px] text-neutral-700"
        @click="applyHint(h)"
      >
        {{ h }}
      </button>
    </div>

    <div class="flex items-center gap-2 pt-1">
      <template v-if="editable">
        <select v-model.number="draft.duration" class="rounded-full border border-neutral-200 px-3 py-1.5 text-xs bg-white" data-testid="cv-duration">
          <option v-for="d in durations" :key="d" :value="d">{{ d }} 秒</option>
        </select>
        <span class="text-[11px] text-neutral-400">改文案不花钱，生成时才用上</span>
        <button
          type="button"
          :disabled="submitting || !dirty || narrationLen > limit"
          class="ml-auto px-4 py-1.5 rounded-full bg-[#0b57d0] text-white text-xs disabled:opacity-40"
          data-testid="cv-save"
          @click="save"
        >
          保存镜头
        </button>
      </template>

      <template v-else-if="reviewing">
        <button
          v-if="canUseVersion && viewedVersion"
          type="button"
          :disabled="submitting"
          class="px-3 py-1.5 rounded-full border border-neutral-300 text-xs hover:bg-neutral-50 disabled:opacity-40"
          data-testid="cv-use-version"
          @click="emit('use-version', viewedVersion.n)"
        >
          改用 v{{ viewedVersion.n }}
        </button>
        <button
          type="button"
          :disabled="submitting || !note.trim()"
          :class="['px-4 py-1.5 rounded-full text-xs disabled:opacity-40', confirming ? 'bg-orange-500 text-white' : 'bg-neutral-900 text-white']"
          data-testid="cv-regenerate"
          @click="regenerate"
        >
          {{ confirming ? `确认重拍 · 约 ¥${cost.toFixed(2)}` : "重拍一版" }}
        </button>
        <button v-if="confirming" type="button" class="px-2 py-1.5 text-xs text-neutral-500" @click="confirming = false">取消</button>
        <button
          type="button"
          :disabled="submitting"
          class="ml-auto px-4 py-1.5 rounded-full bg-emerald-600 text-white text-xs disabled:opacity-40"
          data-testid="cv-continue"
          @click="emit('continue')"
        >
          用当前版，继续 →
        </button>
      </template>
    </div>
  </div>
</template>
