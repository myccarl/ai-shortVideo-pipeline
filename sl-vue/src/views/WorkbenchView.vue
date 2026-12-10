<script setup lang="ts">
import { computed, onMounted, onUnmounted, shallowRef, watch } from "vue";
import { useRouter } from "vue-router";
import ClipReviewStage from "@/components/workbench/ClipReviewStage.vue";
import FinalVideoStage from "@/components/workbench/FinalVideoStage.vue";
import MessageFeed from "@/components/workbench/MessageFeed.vue";
import ProjectStatusBadge from "@/components/workbench/ProjectStatusBadge.vue";
import StoryboardEditor from "@/components/workbench/StoryboardEditor.vue";
import { useProjectEvents } from "@/composables/useProjectEvents";
import { useWebProjectStore } from "@/stores/webProjectStore";
import type { ReviewClipPayload, UpdateShotPayload } from "@/types/web";

const props = defineProps<{ id: string }>();
const router = useRouter();
const store = useWebProjectStore();

const sseController = shallowRef<ReturnType<typeof useProjectEvents> | null>(null);

function setupSse(projectId: string, afterId: number): void {
  if (sseController.value) {
    sseController.value.disconnect();
    sseController.value = null;
  }
  const ctrl = useProjectEvents({
    projectId,
    initialLastEventId: afterId,
    onEvent: (ev) => store.applyEvent(ev),
  });
  sseController.value = ctrl;
  ctrl.connect(afterId);
}

const connectionState = computed(() => sseController.value?.connectionState.value ?? "idle");

async function initProject(projectId: string): Promise<void> {
  store.resetCurrentProject();
  const detail = await store.loadProject(projectId);
  if (detail) {
    setupSse(projectId, store.lastEventId);
  }
}

onMounted(() => {
  void store.loadOptions();
  void initProject(props.id);
});

watch(
  () => props.id,
  (nextId, prevId) => {
    if (nextId && nextId !== prevId) {
      void initProject(nextId);
    }
  },
);

onUnmounted(() => {
  if (sseController.value) {
    sseController.value.disconnect();
    sseController.value = null;
  }
});

const project = computed(() => store.currentProject);

const STEPS = [
  { key: "script", label: "写稿与方案" },
  { key: "plan", label: "选择方案" },
  { key: "storyboard", label: "编辑分镜" },
  { key: "review", label: "逐段生成审核" },
  { key: "final", label: "成片与评分" },
] as const;

const currentStepIndex = computed(() => {
  const st = project.value?.status;
  if (!st || st === "scripting") return 0;
  if (st === "planned") return 1;
  if (st === "storyboard_ready") return 2;
  if (st === "generating" || st === "reviewing" || st === "postprod" || st === "interrupted") return 3;
  if (st === "completed") return 4;
  return 0;
});

async function handleSelectPlan(choice: number): Promise<void> {
  await store.selectPlan(choice);
}

async function handleSaveShot(index: number, payload: UpdateShotPayload): Promise<void> {
  await store.saveShot(index, payload);
}

async function handleStartGeneration(): Promise<void> {
  await store.startGenerate();
}

async function handleReviewClip(index: number, payload: ReviewClipPayload): Promise<void> {
  await store.reviewClip(index, payload);
}

async function handleResume(): Promise<void> {
  await store.resume();
}

async function handleSubmitScore(score: number): Promise<void> {
  await store.submitScore(score);
}
</script>

<template>
  <div class="h-full flex flex-col gap-4 max-w-[1680px] mx-auto">
    <!-- Top bar -->
    <div
      v-if="project"
      class="bg-slate-900/90 border border-slate-800 rounded-xl px-4 py-3 flex flex-wrap items-center justify-between gap-3 shrink-0"
    >
      <div class="flex items-center gap-3 min-w-0">
        <button
          type="button"
          class="px-2.5 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 text-xs border border-slate-700 shrink-0"
          @click="router.push({ name: 'projects' })"
        >
          ← 项目列表
        </button>
        <div class="min-w-0">
          <div class="flex items-center gap-2.5">
            <h1 class="text-base font-bold text-slate-100 truncate">{{ project.title }}</h1>
            <ProjectStatusBadge :status="project.status" />
          </div>
          <p class="text-xs text-slate-400 truncate mt-0.5">
            {{ store.progressMessage || project.theme }}
          </p>
        </div>
      </div>

      <div class="flex flex-wrap items-center gap-2.5">
        <!-- Cost pill -->
        <div class="px-3 py-1.5 rounded-lg bg-slate-950 border border-slate-800 text-xs text-slate-300 font-mono">
          预估 ¥{{ project.cost.estimated_total_cny.toFixed(2) }}
          <span class="text-slate-600 mx-1">/</span>
          已花 ¥{{ project.cost.spent_cny.toFixed(2) }}
        </div>

        <!-- Interrupted Resume CTA -->
        <button
          v-if="project.status === 'interrupted'"
          type="button"
          :disabled="store.submitting"
          class="px-3.5 py-1.5 rounded-lg bg-orange-600 hover:bg-orange-500 disabled:bg-slate-700 text-white text-xs font-medium"
          @click="handleResume"
        >
          {{ store.submitting ? "续跑中..." : "从中断处续跑" }}
        </button>

        <!-- Legacy Canvas / Grid shortcuts -->
        <button
          v-if="project.storyboard_id"
          type="button"
          class="px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs border border-slate-700"
          @click="router.push({ name: 'canvas', params: { storyboardId: project.storyboard_id } })"
        >
          画布视图
        </button>
        <button
          v-if="project.storyboard_id"
          type="button"
          class="px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs border border-slate-700"
          @click="router.push({ name: 'grid', params: { storyboardId: project.storyboard_id } })"
        >
          网格视图
        </button>
      </div>

      <!-- Thin progress bar -->
      <div class="w-full h-1.5 rounded-full bg-slate-800 overflow-hidden">
        <div
          class="h-full bg-gradient-to-r from-indigo-500 to-emerald-400 transition-all duration-300"
          :style="{ width: `${Math.min(100, Math.max(0, store.progressPercent || (project.status === 'completed' ? 100 : 10)))}%` }"
        />
      </div>
    </div>

    <!-- Error / Notice banners -->
    <div
      v-if="store.error"
      class="rounded-xl bg-rose-500/10 border border-rose-500/30 px-4 py-2.5 text-sm text-rose-300 flex items-center justify-between"
    >
      <span>{{ store.error }}</span>
      <button type="button" class="text-xs underline" @click="store.clearFeedback()">关闭</button>
    </div>
    <div
      v-if="store.notice"
      class="rounded-xl bg-emerald-500/10 border border-emerald-500/30 px-4 py-2.5 text-sm text-emerald-300 flex items-center justify-between"
    >
      <span>{{ store.notice }}</span>
      <button type="button" class="text-xs underline" @click="store.clearFeedback()">关闭</button>
    </div>

    <!-- Loading state -->
    <div v-if="store.loading && !project" class="flex-1 flex items-center justify-center text-slate-400 text-sm">
      正在加载项目工作台...
    </div>

    <!-- 3-column workbench layout -->
    <div v-else-if="project" class="flex-1 min-h-0 grid grid-cols-1 lg:grid-cols-12 gap-4">
      <!-- Left step rail -->
      <nav class="lg:col-span-2 bg-slate-900/90 border border-slate-800 rounded-xl p-3 space-y-1.5 self-start">
        <div class="text-[11px] uppercase tracking-wider text-slate-500 px-2 pb-1">生产阶段</div>
        <div
          v-for="(step, idx) in STEPS"
          :key="step.key"
          :class="[
            'flex items-center gap-2.5 px-3 py-2.5 rounded-lg text-xs font-medium border transition-colors',
            idx === currentStepIndex
              ? 'bg-indigo-600/20 border-indigo-500/60 text-indigo-100'
              : idx < currentStepIndex
                ? 'bg-emerald-500/10 border-emerald-500/20 text-emerald-300'
                : 'bg-slate-950/40 border-transparent text-slate-500',
          ]"
        >
          <span
            :class="[
              'w-5 h-5 rounded-full flex items-center justify-center text-[11px] font-mono shrink-0',
              idx < currentStepIndex
                ? 'bg-emerald-500/30 text-emerald-200'
                : idx === currentStepIndex
                  ? 'bg-indigo-500 text-white'
                  : 'bg-slate-800 text-slate-500',
            ]"
          >
            {{ idx < currentStepIndex ? "✓" : idx + 1 }}
          </span>
          <span>{{ step.label }}</span>
        </div>
      </nav>

      <!-- Center main panel -->
      <section class="lg:col-span-7 space-y-4 overflow-y-auto pr-1">
        <!-- Stage 0: Scripting -->
        <div
          v-if="project.status === 'scripting'"
          class="bg-slate-900/90 border border-slate-800 rounded-2xl p-10 text-center space-y-4"
        >
          <div class="w-10 h-10 border-2 border-indigo-500 border-t-transparent rounded-full animate-spin mx-auto" />
          <div>
            <h2 class="text-lg font-semibold text-slate-100">正在撰写脚本与规划多套方案...</h2>
            <p class="text-sm text-slate-400 mt-1">
              {{ store.progressMessage || "系统正在结合选题与风格生成多个可拍方案，完成后自动展示。" }}
            </p>
          </div>
        </div>

        <!-- Stage 1: Plan Selection -->
        <div v-else-if="project.status === 'planned'" class="space-y-4">
          <div class="bg-slate-900/90 border border-slate-800 rounded-xl p-4">
            <h2 class="text-base font-semibold text-slate-100">
              选择拍摄方案（共 {{ project.plans.length }} 套）
            </h2>
            <p class="text-xs text-slate-400 mt-0.5">
              对比不同切入角度、段数、时长与预估费用，选择一套进入分镜编辑。
            </p>
          </div>

          <div class="grid grid-cols-1 gap-4">
            <div
              v-for="plan in project.plans"
              :key="plan.choice"
              class="bg-slate-900/90 border border-slate-800 hover:border-indigo-500/50 rounded-xl p-5 space-y-3 transition-colors"
            >
              <div class="flex flex-wrap items-start justify-between gap-3">
                <div>
                  <div class="flex items-center gap-2">
                    <span class="px-2 py-0.5 rounded bg-indigo-500/20 text-indigo-300 text-xs font-mono font-semibold">
                      方案 {{ plan.choice }}
                    </span>
                    <span class="text-xs text-slate-400">
                      {{ plan.clip_count }} 段 · 约 {{ Math.round(plan.total_duration_sec) }} 秒 · 预估 ¥{{
                        plan.estimated_cost_cny.toFixed(2)
                      }}
                    </span>
                  </div>
                  <h3 class="text-base font-semibold text-slate-100 mt-1.5">{{ plan.angle }}</h3>
                  <p v-if="plan.quality_reason" class="text-xs text-slate-400 mt-0.5">
                    {{ plan.quality_reason }}
                  </p>
                </div>

                <button
                  type="button"
                  :disabled="store.submitting"
                  class="px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 disabled:bg-slate-700 text-white text-xs font-medium shrink-0 transition-colors"
                  @click="handleSelectPlan(plan.choice)"
                >
                  {{ store.submitting ? "准备分镜中..." : "选用此方案" }}
                </button>
              </div>

              <p class="text-xs text-slate-300 bg-slate-950/70 rounded-lg p-3 border border-slate-800/80 leading-relaxed">
                {{ plan.narration_summary || "暂无口播摘要" }}
              </p>

              <div class="space-y-1.5">
                <div
                  v-for="clip in plan.clips"
                  :key="clip.clip_no"
                  class="flex items-start gap-2 text-xs text-slate-300 px-2.5 py-1.5 rounded bg-slate-950/40"
                >
                  <span class="font-mono text-indigo-400 shrink-0">#{{ clip.clip_no }} ({{ clip.duration_sec }}s)</span>
                  <span class="text-slate-200">{{ clip.narration_segment || clip.scene_summary }}</span>
                </div>
              </div>
            </div>
          </div>
        </div>

        <!-- Stage 2: Storyboard Editing -->
        <StoryboardEditor
          v-else-if="project.status === 'storyboard_ready'"
          :shots="project.shots"
          :submitting="store.submitting"
          :can-start-generation="true"
          :durations="project.video?.durations || [5, 10]"
          :chars-per-sec="store.options?.narration_chars_per_sec || 8.2"
          :provider-label="project.video?.label || ''"
          :estimated-total="project.cost?.estimated_total_cny ?? null"
          :budget="project.cost?.budget_cny || 0"
          :over-budget="!!project.cost?.over_budget"
          :price-verified="project.cost?.price_verified !== false"
          @save-shot="handleSaveShot"
          @start-generation="handleStartGeneration"
        />

        <!-- Stage 3: Generating / Reviewing / Postprod -->
        <ClipReviewStage
          v-else-if="
            project.status === 'generating' ||
            project.status === 'reviewing' ||
            project.status === 'postprod'
          "
          :shots="project.shots"
          :current-review-index="project.current_review_index"
          :status="project.status"
          :submitting="store.submitting"
          @review="handleReviewClip"
        />

        <!-- Stage 4: Completed -->
        <FinalVideoStage
          v-else-if="project.status === 'completed' && project.final_video"
          :final-video="project.final_video"
          :submitting="store.submitting"
          @submit-score="handleSubmitScore"
        />

        <!-- Interrupted / Failed / Cancelled -->
        <div
          v-else
          class="bg-slate-900/90 border border-slate-800 rounded-2xl p-6 space-y-4"
        >
          <div class="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 class="text-base font-semibold text-slate-100">
                {{
                  project.status === "interrupted"
                    ? "任务因服务重启中断，可继续未完成的片段"
                    : project.status === "cancelled"
                      ? "项目已取消"
                      : "任务执行失败"
                }}
              </h2>
              <p v-if="project.error" class="text-xs text-rose-300 mt-1">{{ project.error }}</p>
            </div>
            <button
              v-if="project.status === 'interrupted'"
              type="button"
              :disabled="store.submitting"
              class="px-4 py-2 rounded-lg bg-orange-600 hover:bg-orange-500 text-white text-xs font-medium"
              @click="handleResume"
            >
              从中断处续跑
            </button>
          </div>

          <StoryboardEditor
            v-if="project.shots.length > 0"
            :shots="project.shots"
            :submitting="store.submitting"
            :can-start-generation="false"
            @save-shot="handleSaveShot"
          />
        </div>
      </section>

      <!-- Right live message feed -->
      <div class="lg:col-span-3 min-h-[380px] lg:h-[calc(100vh-14rem)]">
        <MessageFeed :events="project.events" :connection-state="connectionState" />
      </div>
    </div>
  </div>
</template>
