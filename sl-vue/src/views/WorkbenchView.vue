<script setup lang="ts">
import { tx, txServer } from "@/i18n";
// 项目工作台（W2 改版，D 布局 · 浅色）：左镜头栏 / 中大画面 + 版本条 + 时间线 / 右对话·版本历史·报告
import { computed, reactive, ref, toRef, watch } from "vue";
import { useRouter } from "vue-router";
import { DEMO_MODE } from "@/demo/mode";
import FilmNotes from "@/demo/FilmNotes.vue";
import StudioCenter from "@/components/studio/StudioCenter.vue";
import StudioShotRail from "@/components/studio/StudioShotRail.vue";
import StudioSidePanel from "@/components/studio/StudioSidePanel.vue";
import { toStudioShots, type StudioSelection } from "@/components/studio/studioTypes";
import { buildAuthorizedAssetUrl } from "@/api/webApi";
import { useStudioProject } from "@/composables/useStudioProject";
import type { UpdateShotPayload } from "@/types/web";

const props = defineProps<{ id: string }>();
const router = useRouter();

// 选中项：用户点过就用用户的；否则跟着进度走（审核中的镜头 → 成片 → 第一个镜头）
const selectedRaw = ref<StudioSelection | null>(null);
// 非审核中的镜头只在本地预览旧版本（不改后端）
const previewVersion = reactive<Record<number, number>>({});

const { store, connectionState } = useStudioProject(toRef(props, "id"), () => {
  selectedRaw.value = null;
  for (const k of Object.keys(previewVersion)) delete previewVersion[Number(k)];
});

const project = computed(() => store.currentProject);
const showcase = computed(() => DEMO_MODE && project.value?.preferences?.style_name === "demo-film");
watch(showcase, (visible) => {
  if (visible) window.scrollTo(0, 0);
}, { flush: "post" });
const shots = computed(() => (project.value ? toStudioShots(project.value) : []));
const finalUrl = computed(() => (project.value?.final_video?.url ? buildAuthorizedAssetUrl(project.value.final_video.url) : ""));
const totalDuration = computed(() => shots.value.reduce((a, s) => a + s.duration, 0));
const totalCost = computed(() => project.value?.cost?.estimated_total_cny ?? 0);

const selected = computed<StudioSelection>(() => {
  if (selectedRaw.value !== null) return selectedRaw.value;
  const p = project.value;
  if (p?.status === "reviewing" && p.current_review_index != null) return p.current_review_index;
  if (finalUrl.value) return "final";
  return shots.value[0]?.index ?? 0;
});
// 审核推进到新镜头、或成片出来时，自动跳过去
watch(
  () => project.value?.current_review_index,
  (idx) => {
    if (idx != null) selectedRaw.value = null;
  },
);
watch(finalUrl, (url) => {
  if (url) selectedRaw.value = null;
});

function select(v: StudioSelection): void {
  selectedRaw.value = v;
}

async function pickVersion(index: number, n: number): Promise<void> {
  const shot = shots.value.find((s) => s.index === index);
  if (!shot) return;
  if (shot.isReviewing) {
    delete previewVersion[index];
    if (n !== shot.currentVersion) await store.selectVersion(index, n);
  } else {
    previewVersion[index] = n;
  }
}

async function saveShot(index: number, payload: UpdateShotPayload): Promise<void> {
  await store.saveShot(index, payload);
}

async function regenerate(index: number, note: string): Promise<void> {
  delete previewVersion[index];
  await store.reviewClip(index, { action: "regenerate", note });
}

async function continueClip(index: number): Promise<void> {
  await store.reviewClip(index, { action: "continue" });
}

function openLegacy(name: "canvas" | "grid"): void {
  const sid = project.value?.storyboard_id;
  if (sid) void router.push({ name, params: { storyboardId: sid } });
}
</script>

<template>
  <div class="-m-5 md:-m-8 flex flex-col" :class="showcase ? 'h-dvh lg:h-[calc(100dvh-6.25rem)]' : 'lg:h-[calc(100vh-4rem)]'">
    <div v-if="store.error" class="shrink-0 bg-rose-50 border-b border-rose-200 px-5 py-2 text-sm text-rose-700 flex items-center justify-between">
      <span>{{ txServer(store.error) }}</span>
      <button type="button" class="text-xs underline" @click="store.clearFeedback()">{{ tx("关闭") }}</button>
    </div>
    <div v-else-if="store.notice" class="shrink-0 bg-emerald-50 border-b border-emerald-200 px-5 py-2 text-sm text-emerald-700 flex items-center justify-between">
      <span>{{ txServer(store.notice) }}</span>
      <button type="button" class="text-xs underline" @click="store.clearFeedback()">{{ tx("关闭") }}</button>
    </div>

    <div v-if="project?.studio_selection" class="shrink-0 flex flex-wrap items-center gap-3 bg-blue-50 px-5 py-2 text-sm">
      <span>{{ tx("创作方案 · {0} · 修订 {1} {2}", [txServer(project.studio_selection.name), project.studio_selection.revision, project.studio_selection.whole ? tx(" · 含整场素材") : '']) }}</span>
      <a v-if="project.studio_selection.asset_id" :href="buildAuthorizedAssetUrl('/api/v1/web/assets/' + project.studio_selection.asset_id)"
        class="text-blue-700" target="_blank" rel="noopener">{{ tx("只读播放") }}</a>
      <span v-else>{{ tx("此修订暂无可用成片") }}</span>
      <button class="text-blue-700" @click="router.push({name:'project-canvas',params:{id},query:{studio:project.studio_selection.branch_id}})">{{ tx("进入创作模式编辑") }}</button>
    </div>

    <div v-if="store.loading && !project" class="flex-1 flex items-center justify-center text-neutral-500 text-sm">{{ tx("正在加载项目…") }}</div>

    <div
      v-else-if="project"
      class="flex-1 min-h-0 grid grid-cols-1 lg:grid-cols-[200px_minmax(0,1fr)_380px] lg:grid-rows-1"
      :class="showcase ? 'max-lg:grid-rows-[clamp(22rem,50dvh,36rem)_minmax(0,1fr)]' : 'grid-rows-[max(32rem,75vh)_15rem_25rem] sm:grid-cols-[180px_minmax(0,1fr)] sm:grid-rows-[max(32rem,75vh)_25rem]'"
      data-testid="studio"
    >
      <StudioShotRail
        :class="{ 'max-lg:hidden': showcase }"
        :landscape="showcase"
        :title="project.title"
        :shots="shots"
        :selected="selected"
        :final-url="finalUrl"
        :total-duration="totalDuration"
        :total-cost="totalCost"
        @select="select"
      />
      <StudioCenter
        :showcase="showcase"
        class="max-sm:row-start-1"
        :project="project"
        :shots="shots"
        :selected="selected"
        :preview-version="previewVersion"
        :final-url="finalUrl"
        :submitting="store.submitting"
        :progress-percent="store.progressPercent"
        :progress-message="store.progressMessage"
        :connection-state="connectionState"
        :chars-per-sec="store.options?.narration_chars_per_sec || 8.2"
        @back="router.push({ name: 'projects', query: showcase ? { section: 'works' } : {} })"
        @select="select"
        @select-plan="store.selectPlan"
        @save-shot="saveShot"
        @start-generation="store.startGenerate"
        @continue="continueClip"
        @pick-version="pickVersion"
        @resume="store.resume"
        @open="openLegacy"
        @open-canvas="router.push({ name: 'project-canvas', params: { id } })"
      />
      <FilmNotes v-if="showcase" :project="project" :selected="selected" @select="select" />
      <StudioSidePanel v-else
        class="sm:max-lg:col-span-2"
        :project="project"
        :shots="shots"
        :selected="selected"
        :preview-version="previewVersion"
        :submitting="store.submitting"
        @select="select"
        @regenerate="regenerate"
        @save-shot="saveShot"
        @pick-version="pickVersion"
        @score="store.submitScore"
      />
    </div>

    <div v-else class="flex-1 flex items-center justify-center text-neutral-500 text-sm">{{ tx("项目不存在或已被删除") }}</div>
  </div>
</template>
