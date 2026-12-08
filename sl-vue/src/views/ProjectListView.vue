<script setup lang="ts">
import { onMounted } from "vue";
import { useRouter } from "vue-router";
import { buildAuthorizedAssetUrl } from "@/api/webApi";
import ProjectStatusBadge from "@/components/workbench/ProjectStatusBadge.vue";
import { useWebProjectStore } from "@/stores/webProjectStore";

const router = useRouter();
const store = useWebProjectStore();

onMounted(() => {
  void store.loadProjects();
});

function formatDate(iso: string): string {
  if (!iso) return "";
  try {
    const d = new Date(iso.endsWith("Z") ? iso : `${iso}Z`);
    return d.toLocaleString("zh-CN", { hour12: false });
  } catch {
    return iso.slice(0, 16).replace("T", " ");
  }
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
        <h1 class="text-2xl font-bold text-slate-100">视频创作项目</h1>
        <p class="text-sm text-slate-400 mt-1">
          新建选题、编辑分镜、逐段审核与下载成片，一站式完成短视频生产。
        </p>
      </div>
      <div class="flex items-center gap-2.5">
        <button
          type="button"
          :disabled="store.loading"
          class="px-3.5 py-2 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 text-sm border border-slate-700 transition-colors"
          @click="store.loadProjects()"
        >
          {{ store.loading ? "刷新中..." : "刷新列表" }}
        </button>
        <button
          type="button"
          class="px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-sm font-medium shadow-lg shadow-indigo-950/50 transition-colors"
          @click="router.push({ name: 'project-new' })"
        >
          + 新建项目
        </button>
      </div>
    </div>

    <!-- Error banner -->
    <div
      v-if="store.error"
      class="rounded-xl bg-rose-500/10 border border-rose-500/30 px-4 py-3 text-sm text-rose-300"
    >
      {{ store.error }}
    </div>

    <!-- Loading skeleton -->
    <div v-if="store.loading && store.projects.length === 0" class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
      <div
        v-for="i in 3"
        :key="i"
        class="h-48 rounded-xl bg-slate-900/70 border border-slate-800 animate-pulse"
      />
    </div>

    <!-- Empty state -->
    <div
      v-else-if="store.projects.length === 0"
      class="rounded-2xl bg-slate-900/80 border border-dashed border-slate-700 p-12 text-center space-y-4"
    >
      <div class="text-4xl">🎬</div>
      <div class="space-y-1">
        <h2 class="text-lg font-semibold text-slate-100">还没有创作项目</h2>
        <p class="text-sm text-slate-400">输入一个选题，系统会自动完成写稿、多方案规划、分镜与逐段视频生成。</p>
      </div>
      <button
        type="button"
        class="px-5 py-2.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-sm font-medium transition-colors"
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
        class="group bg-slate-900/90 hover:bg-slate-900 border border-slate-800 hover:border-indigo-500/50 rounded-xl overflow-hidden transition-all flex flex-col cursor-pointer"
        @click="router.push({ name: 'workbench', params: { id: proj.id } })"
      >
        <!-- Cover / Banner -->
        <div class="relative h-36 bg-gradient-to-br from-slate-800 via-indigo-950/60 to-slate-900 overflow-hidden">
          <img
            v-if="proj.cover_url"
            :src="buildAuthorizedAssetUrl(proj.cover_url)"
            :alt="proj.title"
            class="w-full h-full object-cover group-hover:scale-105 transition-transform duration-300"
          />
          <div v-else class="w-full h-full flex items-center justify-center px-5 text-center">
            <span class="text-sm font-medium text-slate-300/80 line-clamp-2">{{ proj.title }}</span>
          </div>
          <div class="absolute top-3 left-3">
            <ProjectStatusBadge :status="proj.status" />
          </div>
          <div class="absolute top-3 right-3">
            <span class="px-2 py-0.5 rounded bg-slate-950/75 text-slate-300 text-[11px] border border-slate-700/70">
              {{ MODE_LABELS[proj.mode] || proj.mode }}
            </span>
          </div>
        </div>

        <!-- Card body -->
        <div class="p-4 flex-1 flex flex-col justify-between gap-3">
          <div>
            <h3 class="text-base font-semibold text-slate-100 line-clamp-1 group-hover:text-indigo-300 transition-colors">
              {{ proj.title }}
            </h3>
            <p class="text-xs text-slate-400 mt-1 line-clamp-2">{{ proj.theme }}</p>
            <p v-if="proj.error" class="text-xs text-rose-400 mt-1.5 line-clamp-1">
              {{ proj.error }}
            </p>
          </div>

          <div class="flex items-center justify-between pt-2 border-t border-slate-800/80 text-xs text-slate-400">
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
                class="px-2 py-0.5 rounded bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700 text-[11px]"
                @click="router.push({ name: 'canvas', params: { storyboardId: proj.storyboard_id } })"
              >
                画布
              </button>
              <button
                type="button"
                class="px-2.5 py-0.5 rounded bg-indigo-600/20 hover:bg-indigo-600 text-indigo-300 hover:text-white border border-indigo-500/30 text-[11px] transition-colors"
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
