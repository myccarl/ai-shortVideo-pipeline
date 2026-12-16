<script setup lang="ts">
import { onBeforeUnmount, onMounted } from "vue";
import { useRoute, useRouter } from "vue-router";
import AppHeader from "@/components/layout/AppHeader.vue";
import AppSidebar from "@/components/layout/AppSidebar.vue";
import AppMain from "@/components/layout/AppMain.vue";
import { useAuthStore } from "@/stores/auth";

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
    <AppHeader />
    <div class="flex flex-col lg:flex-row flex-1 min-h-0">
      <AppSidebar />
      <AppMain>
        <router-view />
      </AppMain>
    </div>
  </div>
</template>
