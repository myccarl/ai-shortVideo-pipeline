<script setup lang="ts">
import { tx, txServer } from "@/i18n";
import { computed, ref } from "vue";
import { RouterLink, useRouter } from "vue-router";
import LocaleSwitch from "./LocaleSwitch.vue";
import { useAuthStore } from "@/stores/auth";
import { DEMO_MODE } from "@/demo/mode";
import { DESKTOP_MODE } from "@/desktop/mode";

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
function showWorks() {
  document.getElementById("works")?.scrollIntoView();
}
</script>

<template>
  <header class="relative z-40 flex shrink-0 flex-wrap items-center gap-x-8 border-b border-ink bg-white px-5 text-ink md:px-8 lg:h-16 lg:flex-nowrap">
    <RouterLink to="/" class="flex h-14 items-center font-serif text-[17px] sm:text-[21px] font-semibold tracking-[-0.03em] text-ink">{{ tx("短视频工作台") }}</RouterLink>

    <!-- 窄屏时导航单独一行，左右滑动 -->
    <nav v-if="auth.me" class="nav order-last -mx-5 flex w-screen items-center gap-x-1 overflow-x-auto px-5 text-sm font-medium whitespace-nowrap md:-mx-8 md:px-8 lg:order-none lg:mx-0 lg:w-auto lg:min-w-0 lg:flex-1 lg:px-0">
      <template v-if="DESKTOP_MODE">
        <RouterLink to="/ecom" class="nav-link">{{ tx("带货视频") }}</RouterLink>
        <RouterLink to="/settings" class="nav-link" data-testid="nav-settings">{{ tx("设置") }}</RouterLink>
      </template>
      <template v-else>
        <RouterLink to="/" class="nav-link">{{ tx("首页") }}</RouterLink>
        <button v-if="DEMO_MODE && $route.name === 'projects'" type="button" class="nav-link" @click="showWorks">{{ tx("我的作品") }}</button>
        <RouterLink v-if="!DEMO_MODE" to="/one-click" data-testid="nav-one-click"
          :class="['nav-link', { 'router-link-exact-active': $route.name === 'one-click-story' }]">{{ tx("一键成片") }}</RouterLink>
        <RouterLink to="/projects/new" class="nav-link sm:hidden">{{ tx("新建项目") }}</RouterLink>
        <RouterLink to="/effects" class="nav-link">{{ tx("特效短片") }}</RouterLink>
        <RouterLink to="/characters" class="nav-link">{{ tx("角色库") }}</RouterLink>
        <RouterLink v-if="auth.merchantAccess" to="/merchant" class="nav-link">{{ tx("商家空间") }}</RouterLink>
        <RouterLink to="/ecom" class="nav-link">{{ tx("带货视频") }}</RouterLink>
        <RouterLink to="/tools" class="nav-link">{{ tx("画布入口") }}</RouterLink>
        <RouterLink to="/sessions" class="nav-link">{{ tx("会话历史") }}</RouterLink>
        <RouterLink v-if="auth.me.is_admin" to="/admin" class="nav-link">{{ tx("客户管理") }}</RouterLink>
      </template>
    </nav>

    <div class="ml-auto flex items-center gap-x-4 sm:gap-x-5">
      <span v-if="DESKTOP_MODE" class="text-xs" data-testid="usage-badge">{{ usageText }}</span>
      <button
        v-else-if="auth.me"
        type="button"
        data-testid="user-menu"
        class="account flex items-center gap-2 whitespace-nowrap py-1 text-xs hover:underline"
        @click="menuOpen = !menuOpen"
      >
        <span class="font-medium">{{ txServer(auth.me.display_name) }}</span>
        <span class="hidden text-ink xl:inline">{{ txServer(auth.me.workspace.name) }}</span>
        <span v-if="usageText" data-testid="usage-badge" :class="['hidden sm:inline', nearLimit ? 'font-semibold text-rose-800' : 'text-ink']">{{ usageText }}</span>
      </button>
      <LocaleSwitch />
      <RouterLink v-if="auth.me && !DESKTOP_MODE" to="/projects/new" class="hidden whitespace-nowrap bg-ink px-4 py-2 text-sm font-medium text-white hover:bg-black sm:block">{{ tx("新建项目") }}</RouterLink>
    </div>

    <div
      v-if="menuOpen && auth.me"
      class="night absolute right-5 top-14 z-50 w-48 rounded-xl bg-white border border-neutral-200 shadow-2xl py-1 text-sm text-neutral-900"
    >
      <RouterLink to="/account" class="block px-4 py-2 hover:bg-neutral-50" @click="menuOpen = false">{{ tx("我的账号与用量") }}</RouterLink>
      <button type="button" data-testid="logout" class="block w-full text-left px-4 py-2 hover:bg-neutral-50" @click="signOut">
        {{ tx("退出登录") }}
      </button>
    </div>
  </header>
</template>

<style scoped>
@media (min-width: 1024px) {
  header:lang(ru) { column-gap: 1rem; min-height: 4rem; height: auto; }
  .nav:lang(ru) { column-gap: 0; flex-wrap: wrap; }
  .nav:lang(ru) .nav-link { padding: 0.3rem 0.45rem; font-size: 13px; }
}
@media (min-width: 1024px) and (max-width: 1407px) {
  header:lang(ru) { padding-inline: 1rem; }
  .account:lang(ru) { flex-direction: column; align-items: flex-start; gap: 0; }
}
@media (max-width: 639px) {
  header > div.ml-auto { max-width: 100%; gap: 0.625rem; }
  .account { min-width: 0; }
  .account > .font-medium { overflow: hidden; text-overflow: ellipsis; }
}
.nav { scrollbar-width: none; }
.nav-link { position: relative; padding: 5px 10px; color: theme("colors.ink"); }
.nav-link:hover, .nav-link.router-link-exact-active { background: theme("colors.ink"); color: #fff; }
</style>
