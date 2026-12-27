<script setup lang="ts">
import { tx } from "@/i18n";
import { computed, ref } from "vue";
import { useRoute } from "vue-router";
import { useWebProjectStore } from "@/stores/webProjectStore";

const route = useRoute();
const store = useWebProjectStore();

const isWorkbenchRoute = computed(() => Boolean(route.meta.workbench) || route.matched?.length === 0);
const currentStoryboardId = computed(() => store.currentProject?.storyboard_id || "");
const collapsed = ref(false);
</script>

<template>
  <!-- Compact horizontal top nav bar on narrow viewports (< lg) -->
  <nav
    v-if="!isWorkbenchRoute"
    data-testid="mobile-top-nav"
    class="film lg:hidden w-full bg-slate-900 border-b border-slate-800 px-3 py-2 flex flex-wrap items-center gap-1.5 text-xs text-slate-200 shrink-0"
  >
    <router-link to="/" class="px-2.5 py-1.5 rounded bg-slate-800/80 hover:bg-slate-700 text-slate-200">
      {{ tx("视频项目列表") }}
    </router-link>
    <router-link to="/projects/new" class="px-2.5 py-1.5 rounded bg-slate-800/80 hover:bg-slate-700 text-slate-200">
      {{ tx("新建视频项目") }}
    </router-link>
    <router-link
      v-if="currentStoryboardId"
      :to="{ name: 'grid', params: { storyboardId: currentStoryboardId } }"
      class="px-2.5 py-1.5 rounded bg-slate-800/80 hover:bg-slate-700 text-slate-200"
    >
      {{ tx("当前项目网格") }}
    </router-link>
    <router-link
      v-if="currentStoryboardId"
      :to="{ name: 'canvas', params: { storyboardId: currentStoryboardId } }"
      class="px-2.5 py-1.5 rounded bg-slate-800/80 hover:bg-slate-700 text-slate-200"
    >
      {{ tx("当前项目画布") }}
    </router-link>
    <router-link to="/tools" class="px-2.5 py-1.5 rounded bg-slate-800/80 hover:bg-slate-700 text-slate-200">
      {{ tx("按 ID 打开分镜") }}
    </router-link>
  </nav>

  <!-- Collapsible desktop sidebar (>= lg) -->
  <aside
    v-if="!isWorkbenchRoute"
    data-testid="desktop-sidebar"
    :class="[
      'film hidden lg:flex flex-col bg-slate-900 border-r border-slate-800 shrink-0 text-slate-200 transition-all duration-150',
      collapsed ? 'w-12 p-2 items-center' : 'w-56 p-4',
    ]"
  >
    <div class="flex items-center justify-between w-full mb-3">
      <div v-if="!collapsed" class="text-xs uppercase tracking-wider text-slate-500">{{ tx("工作台") }}</div>
      <button
        type="button"
        data-testid="sidebar-collapse-btn"
        :title="collapsed ? tx('展开侧栏') : tx('收起侧栏')"
        class="px-1.5 py-1 rounded text-xs text-slate-400 hover:bg-slate-800 hover:text-slate-100"
        @click="collapsed = !collapsed"
      >
        {{ collapsed ? "»" : "«" }}
      </button>
    </div>

    <template v-if="!collapsed">
      <ul class="space-y-1 text-sm mb-5">
        <li>
          <router-link to="/" class="block px-2 py-1.5 rounded text-slate-300 hover:bg-slate-800 hover:text-white">
            {{ tx("视频项目列表") }}
          </router-link>
        </li>
        <li>
          <router-link to="/projects/new" class="block px-2 py-1.5 rounded text-slate-300 hover:bg-slate-800 hover:text-white">
            {{ tx("新建视频项目") }}
          </router-link>
        </li>
      </ul>

      <div class="text-xs uppercase tracking-wider text-slate-500 mb-2">{{ tx("分镜视图") }}</div>
      <ul class="space-y-1 text-sm">
        <li v-if="currentStoryboardId">
          <router-link
            :to="{ name: 'grid', params: { storyboardId: currentStoryboardId } }"
            class="block px-2 py-1.5 rounded text-slate-300 hover:bg-slate-800 hover:text-white"
          >
            {{ tx("当前项目网格") }}
          </router-link>
        </li>
        <li v-if="currentStoryboardId">
          <router-link
            :to="{ name: 'canvas', params: { storyboardId: currentStoryboardId } }"
            class="block px-2 py-1.5 rounded text-slate-300 hover:bg-slate-800 hover:text-white"
          >
            {{ tx("当前项目画布") }}
          </router-link>
        </li>
        <li>
          <router-link to="/tools" class="block px-2 py-1.5 rounded text-slate-300 hover:bg-slate-800 hover:text-white">
            {{ tx("按 ID 打开分镜") }}
          </router-link>
        </li>
      </ul>
    </template>
  </aside>
</template>
