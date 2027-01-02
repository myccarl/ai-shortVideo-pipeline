<script setup lang="ts">
import { tx, txServer } from "@/i18n";
// W2 工作台中间：顶栏 + 按阶段切换的主区域（写稿 / 选方案 / 分镜编辑 / 大画面 + 版本条）+ 时间线
import { computed, reactive, ref, watch } from "vue";
import ProjectStatusBadge from "@/components/workbench/ProjectStatusBadge.vue";
import { buildAuthorizedAssetUrl } from "@/api/webApi";
import { shotNarrationLimit, type UpdateShotPayload, type WebProjectDetail } from "@/types/web";
import type { StudioSelection, StudioShot } from "./studioTypes";

const props = defineProps<{
  project: WebProjectDetail;
  shots: StudioShot[];
  selected: StudioSelection;
  previewVersion: Record<number, number>;
  finalUrl: string;
  showcase?: boolean;
  submitting: boolean;
  progressPercent: number;
  progressMessage: string;
  connectionState: string;
  charsPerSec: number;
}>();

const emit = defineEmits<{
  (e: "back"): void;
  (e: "select", v: StudioSelection): void;
  (e: "select-plan", choice: number): void;
  (e: "save-shot", index: number, payload: UpdateShotPayload): void;
  (e: "start-generation"): void;
  (e: "continue", index: number): void;
  (e: "pick-version", index: number, n: number): void;
  (e: "resume"): void;
  (e: "open", name: "canvas" | "grid"): void;
  (e: "open-canvas"): void;
}>();

const status = computed(() => props.project.status);
const downloadUrl = computed(() => (props.project.final_video?.download_url ? buildAuthorizedAssetUrl(props.project.final_video.download_url) : ""));
const shot = computed(() => (typeof props.selected === "number" ? props.shots.find((s) => s.index === props.selected) ?? null : null));
const shownVersionN = computed(() => (shot.value ? props.previewVersion[shot.value.index] ?? shot.value.currentVersion : 0));
const shownVersion = computed(() => shot.value?.versions.find((v) => v.n === shownVersionN.value) ?? null);
const playerSrc = computed(() => (props.selected === "final" ? props.finalUrl : shownVersion.value?.url ?? ""));
const totalDuration = computed(() => props.shots.reduce((a, s) => a + s.duration, 0));
const durations = computed(() => props.project.video?.durations?.length ? props.project.video.durations : [5, 10]);
const busy = computed(() => ["generating", "postprod", "scripting"].includes(status.value));
const connectionLabel = computed(
  () => ({ idle: tx("未连接"), open: tx("已连接"), connecting: tx("连接中"), reconnecting: tx("重连补发中"), closed: tx("已断开") } as Record<string, string>)[props.connectionState] ?? tx("连接中"),
);

// ── 分镜编辑（storyboard_ready）──
const draft = reactive({ narration: "", visual: "", duration: 5 });
watch(
  shot,
  (s) => {
    if (!s) return;
    draft.narration = s.narration;
    draft.visual = s.raw.kling_prompt || s.raw.image_prompt || s.scene;
    draft.duration = s.duration;
  },
  { immediate: true },
);
const limit = computed(() => shotNarrationLimit(draft.duration, props.charsPerSec));
const narrationLen = computed(() => draft.narration.replace(/\s+/g, "").length);
const dirty = computed(
  () =>
    !!shot.value &&
    (draft.narration !== shot.value.narration ||
      draft.visual !== (shot.value.raw.kling_prompt || shot.value.raw.image_prompt || shot.value.scene) ||
      draft.duration !== shot.value.duration),
);
function save(): void {
  if (!shot.value || narrationLen.value > limit.value) return;
  emit("save-shot", shot.value.index, { narration: draft.narration, visual_prompt: draft.visual, duration_sec: draft.duration });
}

const confirmStart = ref(false);
const estimate = computed(() => props.project.cost?.estimated_total_cny ?? 0);
const overBudget = computed(() => !!props.project.cost?.over_budget);

function stepSelect(delta: number): void {
  if (!props.shots.length) return;
  const cur = typeof props.selected === "number" ? props.shots.findIndex((s) => s.index === props.selected) : -1;
  const next = props.shots[Math.max(0, Math.min(props.shots.length - 1, cur + delta))];
  if (next) emit("select", next.index);
}
</script>

<template>
  <main class="flex flex-col min-h-0 min-w-0 bg-[#ececec]">
    <!-- 顶栏 -->
    <div class="min-h-14 shrink-0 flex flex-wrap items-center gap-x-3 gap-y-1 px-5 py-2 border-b border-black/[0.06] bg-white">
      <button type="button" class="w-8 h-8 rounded-full hover:bg-neutral-100 text-neutral-500" :title="tx('返回项目列表')" @click="emit('back')">←</button>
      <div class="min-w-0 flex-1 basis-44">
        <div class="flex items-center gap-2">
          <h1 class="font-serif text-[15px] truncate" data-testid="studio-title">{{ project.title }}</h1>
          <ProjectStatusBadge class="shrink-0 whitespace-nowrap" :status="project.status" :queue="project.queue" />
        </div>
        <div class="text-[11px] text-neutral-500 truncate">{{ project.theme }}</div>
      </div>
      <div class="ml-auto flex flex-wrap items-center gap-2 whitespace-nowrap text-xs">
        <button v-if="showcase && shot" type="button" class="underline" @click="emit('select','final')">{{ tx("成片") }}</button>
        <span v-if="!showcase" class="flex items-center gap-1 text-neutral-500">
          <span :class="['w-1.5 h-1.5 rounded-full', connectionState === 'open' ? 'bg-emerald-500' : 'bg-amber-400']" />{{ connectionLabel }}
        </span>
        <button v-if="project.status === 'interrupted'" type="button" :disabled="submitting" class="px-3 py-1.5 rounded-sm bg-orange-500 text-white" @click="emit('resume')">{{ tx("从中断处续跑") }}</button>
        <button type="button" class="px-3 py-1.5 rounded-sm bg-neutral-900 text-white" data-testid="open-project-canvas" @click="emit('open-canvas')">{{ tx("画布") }}</button>
        <button v-if="project.storyboard_id" type="button" class="px-3 py-1.5 rounded-sm hover:bg-neutral-100 text-neutral-600" @click="emit('open', 'grid')">{{ tx("分镜网格") }}</button>
        <button v-if="project.storyboard_id" type="button" class="px-3 py-1.5 rounded-sm hover:bg-neutral-100 text-neutral-600" @click="emit('open', 'canvas')">{{ tx("审核画布") }}</button>
      </div>
    </div>
    <div v-if="busy" class="h-0.5 bg-neutral-200 shrink-0">
      <div class="h-full bg-gold-500 transition-all duration-500" :style="{ width: `${Math.max(4, progressPercent)}%` }" />
    </div>

    <!-- 主区域 -->
    <div class="flex-1 min-h-0 overflow-y-auto">
      <!-- 写稿中 -->
      <div v-if="status === 'scripting'" class="h-full flex flex-col items-center justify-center gap-3 text-neutral-500">
        <div class="w-10 h-10 rounded-full border-2 border-neutral-200 border-t-blue-700 animate-spin" />
        <div class="text-sm">{{ txServer(progressMessage) || tx("正在写稿，稍等片刻…") }}</div>
      </div>

      <!-- 选方案 -->
      <div v-else-if="status === 'planned'" class="max-w-4xl mx-auto p-6 space-y-4">
        <div>
          <h2 class="font-serif text-lg ">{{ tx("选一个方案开始") }}</h2>
          <div v-if="project.mode === 'oneclick'" class="space-y-2 text-sm">
            <p>{{ tx("仅带入最新剧本和分镜描述。选用方案后会按模型调整时长，可能产生费用。") }}</p>
            <RouterLink class="underline" :to="{ name:'one-click-story', params:{ id: project.id } }">← {{ tx("一键成片") }}</RouterLink>
          </div>
          <p v-else class="text-sm text-neutral-500">{{ tx("选定后会拆成分镜，生成前还可以逐个镜头修改。") }}</p>
        </div>
        <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
          <div v-for="p in project.plans" :key="p.choice" class="rounded-2xl bg-white border border-neutral-200 p-5 flex flex-col gap-3 hover:shadow-md transition-shadow">
            <div class="flex items-start justify-between gap-3">
              <div class="font-medium leading-snug">{{ txServer(p.angle) }}</div>
              <span class="shrink-0 text-xs text-neutral-500">{{ tx("方案 {0}", [p.choice]) }}</span>
            </div>
            <div class="text-xs text-neutral-500">{{ tx("{0} 个镜头 · {1}s · 约 ¥{2}", [p.clip_count, p.total_duration_sec, p.estimated_cost_cny.toFixed(2)]) }}</div>
            <p class="text-sm text-neutral-700 leading-relaxed line-clamp-4">{{ p.narration_summary }}</p>
            <button type="button" :disabled="submitting" class="mt-auto self-start px-4 py-1.5 rounded-sm bg-neutral-900 text-white text-sm disabled:opacity-50" @click="emit('select-plan', p.choice)">
              {{ submitting ? tx("处理中…") : tx("选用这个方案") }}
            </button>
          </div>
        </div>
      </div>

      <!-- 分镜编辑 -->
      <div v-else-if="status === 'storyboard_ready'" class="max-w-3xl mx-auto p-6 space-y-4">
        <div class="rounded-2xl bg-white border border-neutral-200 p-4 flex flex-wrap items-center gap-3">
          <div class="text-sm">
            <div class="font-medium">{{ tx("分镜已就绪，生成前可以逐个镜头修改") }}</div>
            <div class="text-xs text-neutral-500" data-testid="estimate-banner">
              {{ tx("{0}预估 ¥{1}", [project.video?.label ? `${txServer(project.video.label)} · ` : "", estimate.toFixed(2)]) }}
              <span v-if="project.cost?.budget_cny"> {{ tx("/ 预算 ¥{0}", [project.cost.budget_cny.toFixed(2)]) }}</span>
              <span v-if="project.cost?.price_verified === false" class="text-amber-600">{{ tx("（单价为估算）") }}</span>
            </div>
            <div v-if="overBudget" class="text-xs text-rose-600 mt-1">{{ tx("预估超出项目预算，无法开始生成。") }}</div>
          </div>
          <div class="ml-auto flex flex-wrap items-center gap-2">
            <template v-if="confirmStart">
              <button type="button" :disabled="submitting" class="px-4 py-2 rounded-sm bg-neutral-900 text-white text-sm" @click="confirmStart = false; emit('start-generation')">{{ tx("确认生成 · 约 ¥{0}", [estimate.toFixed(2)]) }}</button>
              <button type="button" class="px-3 py-2 rounded-sm text-sm text-neutral-600 hover:bg-neutral-100" @click="confirmStart = false">{{ tx("取消") }}</button>
            </template>
            <button v-else type="button" :disabled="submitting || overBudget" class="px-5 py-2 rounded-sm bg-neutral-900 text-white text-sm disabled:opacity-40" @click="confirmStart = true">{{ tx("开始生成") }}</button>
          </div>
        </div>

        <div v-if="shot" class="rounded-2xl bg-white border border-neutral-200 p-5 space-y-4">
          <div class="flex items-center gap-2">
            <span class="font-medium">{{ tx("镜头 {0}", [shot.no]) }}</span>
            <label class="ml-auto text-xs text-neutral-500 flex items-center gap-1.5">
              {{ tx("时长") }}
              <select v-model.number="draft.duration" data-testid="duration-select" class="rounded-sm border border-neutral-200 px-2 py-1 text-neutral-800 bg-white">
                <option v-for="d in durations" :key="d" :value="d">{{ tx("{0} 秒", [d]) }}</option>
              </select>
            </label>
          </div>
          <div>
            <div class="flex justify-between text-xs mb-1">
              <span class="text-neutral-600">{{ tx("口播") }}</span>
              <span :class="narrationLen > limit ? 'text-rose-600 font-medium' : 'text-neutral-400'">{{ tx("{0} / {1} 字", [narrationLen, limit]) }}</span>
            </div>
            <textarea v-model="draft.narration" rows="3" :class="['w-full rounded-xl border px-3 py-2 text-sm outline-none', narrationLen > limit ? 'border-rose-400' : 'border-neutral-200 focus:border-blue-700']" />
          </div>
          <div>
            <div class="text-xs text-neutral-600 mb-1">{{ tx("画面描述") }}</div>
            <textarea v-model="draft.visual" rows="3" class="w-full rounded-xl border border-neutral-200 focus:border-blue-700 px-3 py-2 text-sm outline-none" />
          </div>
          <div class="flex items-center justify-end gap-2">
            <span v-if="dirty" class="text-xs text-amber-600">{{ tx("有未保存的修改") }}</span>
            <button type="button" :disabled="!dirty || submitting || narrationLen > limit" class="px-4 py-1.5 rounded-sm border border-neutral-200 text-sm disabled:opacity-40 hover:bg-neutral-100" @click="save">{{ tx("保存这个镜头") }}</button>
          </div>
        </div>
        <div v-else class="text-sm text-neutral-500 text-center py-10">{{ tx("从左边选一个镜头来编辑") }}</div>
      </div>

      <!-- 失败 / 取消 / 中断（没有画面可看时） -->
      <div v-else-if="['failed', 'cancelled', 'interrupted'].includes(status) && !playerSrc" class="h-full flex flex-col items-center justify-center gap-3 text-center px-6">
        <div class="text-base font-medium">{{ status === "failed" ? tx("生成失败") : status === "cancelled" ? tx("已取消") : tx("生成被中断") }}</div>
        <div class="text-sm text-neutral-500 max-w-md">{{ txServer(project.error || "") || tx("可以从中断处继续，已生成的镜头会保留。") }}</div>
        <button v-if="status === 'interrupted'" type="button" class="px-4 py-2 rounded-sm bg-orange-500 text-white text-sm" @click="emit('resume')">{{ tx("从中断处续跑") }}</button>
      </div>

      <!-- 大画面 -->
      <div v-else class="h-full flex flex-col">
        <div class="flex-1 min-h-0 flex items-center justify-center p-5 relative">
          <video
            v-if="playerSrc"
            :key="playerSrc"
            :src="playerSrc"
            controls
            autoplay
            muted
            loop
            playsinline
            class="max-h-full max-w-full rounded-2xl shadow-xl  bg-black"
            data-testid="studio-player"
          />
          <div v-else class="flex flex-col items-center gap-3 text-neutral-500 text-sm">
            <div v-if="busy" class="w-10 h-10 rounded-full border-2 border-neutral-200 border-t-blue-700 animate-spin" />
            {{ busy ? txServer(progressMessage) || tx("正在生成…") : tx("这个镜头还没有画面") }}
          </div>
          <a
            v-if="selected === 'final' && downloadUrl"
            :href="downloadUrl"
            :download="showcase ? project.title + '.mp4' : undefined"
            class="absolute right-5 top-5 px-3 py-1.5 rounded-sm bg-white border border-neutral-200 text-xs shadow-sm hover:bg-neutral-50"
          >
            {{ tx("下载成片") }}
          </a>
        </div>

        <!-- 版本条 -->
        <div v-if="!showcase && shot && shot.versions.length" class="px-5 pb-3 flex flex-wrap items-center gap-2 overflow-x-auto" data-testid="version-strip">
          <span class="text-[11px] text-neutral-500 shrink-0">{{ tx("镜头 {0}", [shot.no]) }}</span>
          <button
            v-for="v in shot.versions"
            :key="v.n"
            type="button"
            :title="txServer(v.note)"
            :class="['shrink-0 px-3 py-1.5 rounded-sm text-xs border transition-colors', v.n === shownVersionN ? 'bg-neutral-900 text-white border-transparent' : 'bg-white border-neutral-200 hover:border-neutral-400']"
            @click="emit('pick-version', shot.index, v.n)"
          >
            v{{ v.n }} · {{ txServer(v.note) }}<span v-if="v.n === shot.currentVersion && shot.status === 'locked'"> 🔒</span>
          </button>
          <button
            v-if="shot.isReviewing"
            type="button"
            :disabled="submitting"
            class="ml-auto shrink-0 px-4 py-1.5 rounded-sm bg-emerald-600 text-white text-xs font-medium disabled:opacity-50"
            data-testid="use-this-version"
            @click="emit('continue', shot.index)"
          >
            {{ project.cost.continue_extra_cny ? tx("前面用得比预估多，追加 ¥{0} 继续 →", [project.cost.continue_extra_cny.toFixed(2)]) : tx("用这版，继续 →") }}
          </button>
          <span v-else-if="shot.status === 'locked'" class="ml-auto shrink-0 text-xs text-emerald-600">{{ tx("已锁定") }}</span>
        </div>
      </div>
    </div>

    <!-- 时间线 -->
    <div v-if="shots.length" class="shrink-0 border-t border-black/[0.06] bg-white px-5 py-3">
      <div class="flex items-center gap-1.5 h-12">
        <button
          v-for="s in shots"
          :key="s.index"
          type="button"
          :style="{ flexGrow: s.duration, flexBasis: 0 }"
          :class="['h-full relative rounded-lg overflow-hidden', s.thumbUrl ? 'bg-black' : 'bg-neutral-100 border border-dashed border-neutral-300', selected === s.index ? 'ring-2 ring-blue-700' : '']"
          @click="emit('select', s.index)"
        >
          <img v-if="showcase && s.raw.first_frame_url" :src="buildAuthorizedAssetUrl(s.raw.first_frame_url)" alt="" class="absolute inset-0 w-full h-full object-cover" />
          <video v-else-if="s.thumbUrl" :src="s.thumbUrl" muted preload="metadata" class="absolute inset-0 w-full h-full object-cover opacity-80" />
          <span class="absolute left-2 bottom-1 text-[10px] font-mono drop-shadow" :class="s.thumbUrl ? 'film text-white' : 'text-neutral-500'">{{ s.no }}<span v-if="!showcase"> · {{ tx("{0} 秒", [s.duration]) }}</span></span>
        </button>
      </div>
      <div class="flex justify-between text-[10px] text-neutral-400 mt-1">
        <span>{{ tx("{0} 秒", [0]) }}</span>
        <span class="space-x-3">
          <button type="button" class="hover:text-neutral-700" @click="stepSelect(-1)">{{ tx("← 上一个") }}</button>
          <button type="button" class="hover:text-neutral-700" @click="stepSelect(1)">{{ tx("下一个 →") }}</button>
        </span>
        <span>{{ tx("{0} 秒", [totalDuration]) }}</span>
      </div>
    </div>
  </main>
</template>
