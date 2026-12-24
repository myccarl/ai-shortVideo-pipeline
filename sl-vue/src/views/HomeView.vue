<script setup lang="ts">
import { tx } from "@/i18n";
import { ref } from "vue";
import { useRouter } from "vue-router";

const router = useRouter();
const planId = ref("");

function open(): void {
  const value = planId.value.trim();
  if (value) {
    router.push({ name: "grid", params: { storyboardId: value } });
  }
}

function openMock(): void {
  router.push({ name: "grid", params: { storyboardId: "MOCK001" } });
}
</script>

<template>
  <div class="max-w-xl bg-slate-900 border border-slate-800 rounded-2xl p-6">
    <h1 class="font-serif text-xl text-slate-100 mb-2">{{ tx("按 ID 打开分镜画布") }}</h1>
    <p class="text-sm text-slate-400 mb-5">{{ tx("输入 storyboard_id 或 plan_id 打开对应的网格 / 画布视图。") }}</p>
    <div class="flex gap-2 mb-4">
      <input
        v-model="planId"
        type="text"
        :placeholder="tx('storyboard_id 或 plan_id')"
        class="flex-1 bg-slate-950 border border-slate-700 rounded-lg px-3 py-2 text-sm text-slate-100 placeholder-slate-500 focus:outline-none focus:border-indigo-500"
        @keyup.enter="open"
      />
      <button class="px-4 py-2 bg-indigo-600 text-white rounded-lg text-sm hover:bg-indigo-500" @click="open">
        {{ tx("打开网格") }}
      </button>
    </div>
    <button class="text-xs text-indigo-300 hover:underline" @click="openMock">
      {{ tx("用 mock 数据演示（5 段，覆盖 5 状态）") }}
    </button>
  </div>
</template>
