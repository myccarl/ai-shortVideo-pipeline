<script setup lang="ts">
import { computed, ref } from "vue";
import { RouterLink, useRouter } from "vue-router";
import { useAuthStore } from "@/stores/auth";

const auth = useAuthStore();
const router = useRouter();
const menuOpen = ref(false);

const usageText = computed(() => {
  const u = auth.usage;
  if (!u) return "";
  return u.budget_cny === null ? `本月 ¥${u.spent_cny.toFixed(2)}` : `本月 ¥${u.spent_cny.toFixed(2)} / ¥${u.budget_cny.toFixed(2)}`;
});
const nearLimit = computed(() => {
  const u = auth.usage;
  return Boolean(u && u.budget_cny !== null && u.budget_cny > 0 && u.spent_cny >= u.budget_cny * 0.8);
});

async function signOut(): Promise<void> {
  menuOpen.value = false;
  await auth.logout();
  await router.push({ name: "login" });
}
</script>

<template>
  <header class="bg-white border-b border-neutral-200 px-5 py-3 flex items-center justify-between text-neutral-900 shrink-0 relative">
    <div class="flex items-center gap-4">
      <RouterLink to="/" class="flex items-center gap-2 text-lg font-bold tracking-tight text-neutral-900">
        <span class="w-7 h-7 rounded-lg bg-[#0b57d0] flex items-center justify-center text-xs font-mono">AI</span>
        <span>短视频工作台</span>
      </RouterLink>
      <span class="hidden sm:inline text-xs text-neutral-500">写稿 · 分镜 · 逐段审核 · 成片交付</span>
    </div>

    <nav v-if="auth.me" class="flex flex-wrap items-center justify-end gap-x-4 gap-y-1 text-sm whitespace-nowrap">
      <RouterLink to="/" class="text-neutral-700 hover:text-neutral-900 transition-colors">项目列表</RouterLink>
      <RouterLink to="/projects/new" class="text-[#0b57d0] hover:text-[#0b57d0] font-medium transition-colors">
        新建项目
      </RouterLink>
      <RouterLink to="/characters" class="text-neutral-700 hover:text-neutral-900 transition-colors">角色库</RouterLink>
      <RouterLink to="/ecom" class="text-neutral-700 hover:text-neutral-900 transition-colors">带货视频</RouterLink>
      <RouterLink to="/tools" class="text-neutral-500 hover:text-neutral-800 transition-colors">画布入口</RouterLink>
      <RouterLink to="/sessions" class="text-neutral-500 hover:text-neutral-800 transition-colors">会话历史</RouterLink>
      <RouterLink v-if="auth.me.is_admin" to="/admin" class="text-neutral-700 hover:text-neutral-900 transition-colors">
        客户管理
      </RouterLink>

      <button
        type="button"
        data-testid="user-menu"
        class="flex items-center gap-2 whitespace-nowrap px-2.5 py-1 rounded-lg text-xs border border-neutral-200 bg-neutral-50 hover:border-neutral-300"
        @click="menuOpen = !menuOpen"
      >
        <span class="font-medium">{{ auth.me.display_name }}</span>
        <span class="text-neutral-500">{{ auth.me.workspace.name }}</span>
        <span v-if="usageText" data-testid="usage-badge" :class="nearLimit ? 'text-red-600' : 'text-neutral-500'">· {{ usageText }}</span>
      </button>
    </nav>

    <div
      v-if="menuOpen && auth.me"
      class="absolute right-5 top-14 z-50 w-48 rounded-xl bg-white border border-neutral-200 shadow-2xl py-1 text-sm"
    >
      <RouterLink to="/account" class="block px-4 py-2 hover:bg-neutral-50" @click="menuOpen = false">我的账号与用量</RouterLink>
      <button type="button" data-testid="logout" class="block w-full text-left px-4 py-2 hover:bg-neutral-50" @click="signOut">
        退出登录
      </button>
    </div>
  </header>
</template>
