<script setup lang="ts">
import { tx, txServer } from "@/i18n";
import { computed, ref } from "vue";
import { RouterLink, useRouter } from "vue-router";
import LocaleSwitch from "./LocaleSwitch.vue";
import { useAuthStore } from "@/stores/auth";

const auth = useAuthStore();
const router = useRouter();
const menuOpen = ref(false);

const usageText = computed(() => {
  const u = auth.usage;
  if (!u) return "";
  return u.budget_cny === null ? tx("本月 ¥{0}", [u.spent_cny.toFixed(2)]) : tx("本月 ¥{0} / ¥{1}", [u.spent_cny.toFixed(2), u.budget_cny.toFixed(2)]);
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
  <header class="bg-neutral-950 border-b border-white/10 px-5 md:px-8 py-2 min-h-16 flex flex-wrap items-center justify-between gap-x-6 gap-y-2 text-white shrink-0 relative">
    <div class="flex items-center gap-4">
      <RouterLink to="/" class="font-serif text-[22px] tracking-[0.12em] text-white">{{ tx("短视频工作台") }}</RouterLink>
    </div>

    <nav v-if="auth.me" class="flex flex-wrap items-center gap-x-6 md:justify-end gap-y-1 text-[13px] whitespace-nowrap">
      <RouterLink to="/" class="nav-link text-slate-300 hover:text-white">{{ tx("首页") }}</RouterLink>
      <RouterLink to="/projects/new" class="nav-link text-slate-300 hover:text-white">
        {{ tx("新建项目") }}
      </RouterLink>
      <RouterLink to="/characters" class="nav-link text-slate-300 hover:text-white">{{ tx("角色库") }}</RouterLink>
      <RouterLink to="/ecom" class="nav-link text-slate-300 hover:text-white">{{ tx("带货视频") }}</RouterLink>
      <RouterLink to="/tools" class="nav-link text-slate-300 hover:text-white">{{ tx("画布入口") }}</RouterLink>
      <RouterLink to="/sessions" class="nav-link text-slate-300 hover:text-white">{{ tx("会话历史") }}</RouterLink>
      <RouterLink v-if="auth.me.is_admin" to="/admin" class="nav-link text-slate-300 hover:text-white">
        {{ tx("客户管理") }}
      </RouterLink>

      <button
        type="button"
        data-testid="user-menu"
        class="flex items-center gap-2 whitespace-nowrap border-l border-white/20 py-1 pl-6 text-xs hover:text-white"
        @click="menuOpen = !menuOpen"
      >
        <span class="font-medium">{{ txServer(auth.me.display_name) }}</span>
        <span class="hidden text-slate-400 sm:inline">{{ txServer(auth.me.workspace.name) }}</span>
        <span v-if="usageText" data-testid="usage-badge" :class="nearLimit ? 'text-rose-300' : 'text-slate-400'">· {{ usageText }}</span>
      </button>
      <LocaleSwitch />
    </nav>
    <LocaleSwitch v-else />

    <div
      v-if="menuOpen && auth.me"
      class="absolute right-5 top-14 z-50 w-48 rounded-xl bg-white border border-neutral-200 shadow-2xl py-1 text-sm text-neutral-900"
    >
      <RouterLink to="/account" class="block px-4 py-2 hover:bg-neutral-50" @click="menuOpen = false">{{ tx("我的账号与用量") }}</RouterLink>
      <button type="button" data-testid="logout" class="block w-full text-left px-4 py-2 hover:bg-neutral-50" @click="signOut">
        {{ tx("退出登录") }}
      </button>
    </div>
  </header>
</template>

<style scoped>
.nav-link {
  padding: 4px 0;
  border-bottom: 1px solid transparent;
  transition: border-color 0.2s, color 0.2s;
}
.nav-link:hover { border-color: theme("colors.slate.500"); }
.nav-link.router-link-exact-active { border-color: theme("colors.gold.300"); color: #fff; }
</style>
