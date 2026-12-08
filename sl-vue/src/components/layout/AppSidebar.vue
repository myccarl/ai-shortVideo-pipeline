<script setup lang="ts">
import { computed } from "vue";
import { useRoute } from "vue-router";
import { useWebProjectStore } from "@/stores/webProjectStore";

const route = useRoute();
const store = useWebProjectStore();

const isWorkbenchRoute = computed(() => Boolean(route.meta.workbench));
const currentStoryboardId = computed(() => store.currentProject?.storyboard_id || "");
</script>

<template>
  <aside
    v-if="!isWorkbenchRoute"
    class="w-56 bg-white border-r border-stone-200 p-4 shrink-0"
  >
    <div class="text-xs uppercase tracking-wider text-stone-400 mb-2">工作台</div>
    <ul class="space-y-1 text-sm mb-5">
      <li>
        <router-link to="/" class="block px-2 py-1 rounded text-stone-700 hover:bg-stone-100">
          视频项目列表
        </router-link>
      </li>
      <li>
        <router-link to="/projects/new" class="block px-2 py-1 rounded text-stone-700 hover:bg-stone-100">
          新建视频项目
        </router-link>
      </li>
    </ul>

    <div class="text-xs uppercase tracking-wider text-stone-400 mb-2">分镜视图</div>
    <ul class="space-y-1 text-sm">
      <li v-if="currentStoryboardId">
        <router-link
          :to="{ name: 'grid', params: { storyboardId: currentStoryboardId } }"
          class="block px-2 py-1 rounded text-stone-700 hover:bg-stone-100"
        >
          当前项目网格
        </router-link>
      </li>
      <li v-if="currentStoryboardId">
        <router-link
          :to="{ name: 'canvas', params: { storyboardId: currentStoryboardId } }"
          class="block px-2 py-1 rounded text-stone-700 hover:bg-stone-100"
        >
          当前项目画布
        </router-link>
      </li>
      <li>
        <router-link to="/tools" class="block px-2 py-1 rounded text-stone-700 hover:bg-stone-100">
          按 ID 打开分镜
        </router-link>
      </li>
    </ul>
  </aside>
</template>
