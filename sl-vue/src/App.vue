<script setup lang="ts">
import { tx } from "@/i18n";
import { onBeforeUnmount, onMounted } from "vue";
import { useRoute, useRouter } from "vue-router";
import AppHeader from "@/components/layout/AppHeader.vue";
import AppSidebar from "@/components/layout/AppSidebar.vue";
import AppMain from "@/components/layout/AppMain.vue";
import { useAuthStore } from "@/stores/auth";
import { DEMO_MODE } from "@/demo/mode";

const auth = useAuthStore();
const route = useRoute();
const router = useRouter();

function toLogin(): void {
  auth.me = null;
  if (route.name !== "login") {
    void router.push({ name: "login", query: { redirect: route.fullPath } });
  }
}

onMounted(() => window.addEventListener("auth:required", toLogin));
onBeforeUnmount(() => window.removeEventListener("auth:required", toLogin));
</script>

<template>
  <div class="min-h-screen flex flex-col">
    <div
      v-if="DEMO_MODE"
      class="film bg-neutral-900 text-white text-xs sm:text-sm px-4 py-2 flex flex-wrap items-center justify-center gap-x-3 gap-y-1"
      data-testid="demo-banner"
    >
      <span>{{ tx("在线演示 · 数据为示例，只能浏览，不会真的生成") }}</span>
      <a href="https://github.com/myccarl/ai-shortVideo-pipeline" target="_blank" rel="noopener" class="underline underline-offset-2">{{ tx("部署自己的实例 →") }}</a>
    </div>
    <AppHeader />
    <div class="flex flex-col lg:flex-row flex-1 min-h-0">
      <AppSidebar />
      <AppMain>
        <router-view />
      </AppMain>
    </div>
  </div>
</template>
