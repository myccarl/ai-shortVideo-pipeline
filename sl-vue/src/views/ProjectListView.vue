<script setup lang="ts">
import { onMounted } from "vue";
import { useRouter } from "vue-router";
import { buildAuthorizedAssetUrl } from "@/api/webApi";
import ProjectStatusBadge from "@/components/workbench/ProjectStatusBadge.vue";
import { useWebProjectStore } from "@/stores/webProjectStore";
import { formatTime } from "@/utils/time";

const router = useRouter();
const store = useWebProjectStore();

onMounted(() => {
  void store.loadProjects();
});

function formatDate(iso: string): string {
  return formatTime(iso, { includeDate: true });
}

const MODE_LABELS: Record<string, string> = {
  vertical: "垂类快写",
  creative: "通用创意",
  reference: "模仿爆款",
  baogai: "深度爆改",
  rewrite: "换角度改写",
};
</script>

<template>
  <div class="max-w-7xl mx-auto space-y-6">
    <!-- Top header -->
    <div class="flex flex-wrap items-center justify-between gap-4">
      <div>
        <h1 class="text-2xl font-bold text-neutral-900">视频创作项目</h1>
        <p class="text-sm text-neutral-500 mt-1">
          新建选题、编辑分镜、逐段审核与下载成片，一站式完成短视频生产。
        </p>
      </div>
      <div class="flex items-center gap-2.5">
        <button
          type="button"
          :disabled="store.loading"
          class="px-3.5 py-2 rounded-lg bg-neutral-100 hover:bg-neutral-200 text-neutral-800 text-sm border border-neutral-200 transition-colors"
          @click="store.loadProjects()"
        >
          {{ store.loading ? "刷新中..." : "刷新列表" }}
        </button>
        <button
          type="button"
          class="px-4 py-2 rounded-lg bg-[#0b57d0] hover:bg-[#0842a0] text-white text-sm font-medium shadow-lg shadow-blue-100 transition-colors"
          @click="router.push({ name: 'project-new' })"
        >
          + 新建项目
        </button>
      </div>
    </div>

    <!-- Error banner -->
    <div
      v-if="store.error"
      class="rounded-xl bg-rose-50 border border-rose-200 px-4 py-3 text-sm text-rose-700"
    >
      {{ store.error }}
    </div>

    <!-- Loading skeleton -->
    <div v-if="store.loading && store.projects.length === 0" class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
      <div
        v-for="i in 3"
        :key="i"
        class="h-48 rounded-xl bg-white border border-neutral-200 animate-pulse"
      />
    </div>

    <!-- Empty state -->
    <div
      v-else-if="store.projects.length === 0"
      class="rounded-2xl bg-white border border-dashed border-neutral-200 p-12 text-center space-y-4"
    >
      <div class="text-4xl">🎬</div>
      <div class="space-y-1">
        <h2 class="text-lg font-semibold text-neutral-900">还没有创作项目</h2>
        <p class="text-sm text-neutral-500">输入一个选题，系统会自动完成写稿、多方案规划、分镜与逐段视频生成。</p>
      </div>
      <button
        type="button"
        class="px-5 py-2.5 rounded-lg bg-[#0b57d0] hover:bg-[#0842a0] text-white text-sm font-medium transition-colors"
        @click="router.push({ name: 'project-new' })"
      >
        创建第一个视频项目
      </button>
    </div>

    <!-- Project cards -->
    <div v-else class="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
      <div
        v-for="proj in store.projects"
        :key="proj.id"
        class="group bg-white hover:bg-white border border-neutral-200 hover:border-[#0b57d0] rounded-xl overflow-hidden transition-all flex flex-col cursor-pointer"
        @click="router.push({ name: 'workbench', params: { id: proj.id } })"
      >
        <!-- Cover / Banner -->
        <div class="relative h-36 bg-gradient-to-br from-neutral-100 via-blue-50 to-neutral-200 overflow-hidden">
          <img
            v-if="proj.cover_url"
            :src="buildAuthorizedAssetUrl(proj.cover_url)"
            :alt="proj.title"
            class="w-full h-full object-cover group-hover:scale-105 transition-transform duration-300"
          />
          <div v-else class="w-full h-full flex items-center justify-center px-5 text-center">
            <span class="text-sm font-medium text-neutral-700/80 line-clamp-2">{{ proj.title }}</span>
          </div>
          <div class="absolute top-3 left-3">
            <ProjectStatusBadge :status="proj.status" :queue="proj.queue" />
          </div>
          <div class="absolute top-3 right-3">
            <span class="px-2 py-0.5 rounded bg-white text-neutral-700 text-[11px] border border-neutral-200">
              {{ MODE_LABELS[proj.mode] || proj.mode }}
            </span>
          </div>
        </div>

        <!-- Card body -->
        <div class="p-4 flex-1 flex flex-col justify-between gap-3">
          <div>
            <h3 class="text-base font-semibold text-neutral-900 line-clamp-1 group-hover:text-[#0b57d0] transition-colors">
              {{ proj.title }}
            </h3>
            <p class="text-xs text-neutral-500 mt-1 line-clamp-2">{{ proj.theme }}</p>
            <p v-if="proj.error" class="text-xs text-rose-600 mt-1.5 line-clamp-1">
              {{ proj.error }}
            </p>
          </div>

          <div class="flex items-center justify-between pt-2 border-t border-neutral-200 text-xs text-neutral-500">
            <span>{{ formatDate(proj.created_at) }}</span>
            <div class="flex items-center gap-2" @click.stop>
              <span
                v-if="proj.status === 'interrupted'"
                class="px-2 py-0.5 rounded bg-orange-500/20 text-orange-300 border border-orange-500/30 text-[11px]"
              >
                可续跑
              </span>
              <button
                v-if="proj.storyboard_id"
                type="button"
                class="px-2 py-0.5 rounded bg-neutral-100 hover:bg-neutral-200 text-neutral-700 border border-neutral-200 text-[11px]"
                @click="router.push({ name: 'canvas', params: { storyboardId: proj.storyboard_id } })"
              >
                画布
              </button>
              <button
                type="button"
                class="px-2.5 py-0.5 rounded bg-blue-50 hover:bg-[#0b57d0] text-[#0b57d0] hover:text-neutral-900 border border-[#0b57d0] text-[11px] transition-colors"
                @click="router.push({ name: 'workbench', params: { id: proj.id } })"
              >
                打开
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
