<script setup lang="ts">
import { ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { extractApiError, setWebToken } from "@/api/webApi";
import { useAuthStore } from "@/stores/auth";

const auth = useAuthStore();
const route = useRoute();
const router = useRouter();

const username = ref("");
const password = ref("");
const token = ref("");
const showToken = ref(false);
const busy = ref(false);
const error = ref("");

function next(): void {
  const target = typeof route.query.redirect === "string" && route.query.redirect.startsWith("/") ? route.query.redirect : "/";
  void router.replace(target);
}

async function submit(): Promise<void> {
  if (!username.value.trim() || !password.value) {
    error.value = "请填写账号和密码";
    return;
  }
  busy.value = true;
  error.value = "";
  try {
    await auth.login(username.value.trim(), password.value);
    password.value = "";
    next();
  } catch (err) {
    error.value = extractApiError(err, "登录失败，请稍后再试");
  } finally {
    busy.value = false;
  }
}

async function useToken(): Promise<void> {
  busy.value = true;
  error.value = "";
  setWebToken(token.value);
  try {
    if (await auth.load()) {
      token.value = "";
      next();
    } else {
      setWebToken("");
      error.value = "访问令牌不对";
    }
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <div class="min-h-[70vh] flex items-center justify-center">
    <div class="w-full max-w-sm rounded-2xl bg-white border border-neutral-200 shadow-sm p-6 space-y-4">
      <div>
        <h1 class="text-xl font-semibold">登录</h1>
        <p class="text-sm text-neutral-500 mt-1">账号由管理员开通。忘记密码请联系管理员重置。</p>
      </div>
      <form class="space-y-3" @submit.prevent="submit">
        <input
          v-model="username"
          data-testid="login-username"
          autocomplete="username"
          placeholder="账号"
          class="w-full rounded-lg border border-neutral-200 px-3 py-2 text-sm focus:outline-none focus:border-[#0b57d0]"
        />
        <input
          v-model="password"
          data-testid="login-password"
          type="password"
          autocomplete="current-password"
          placeholder="密码"
          class="w-full rounded-lg border border-neutral-200 px-3 py-2 text-sm focus:outline-none focus:border-[#0b57d0]"
        />
        <p v-if="error" data-testid="login-error" class="text-sm text-red-600">{{ error }}</p>
        <button
          type="submit"
          data-testid="login-submit"
          :disabled="busy"
          class="w-full rounded-lg bg-[#0b57d0] hover:bg-[#0842a0] disabled:opacity-60 text-white text-sm font-medium py-2"
        >
          {{ busy ? "登录中…" : "登录" }}
        </button>
      </form>
      <div class="border-t border-neutral-100 pt-3">
        <button type="button" class="text-xs text-neutral-500 hover:text-neutral-800" @click="showToken = !showToken">
          管理员用访问令牌登录
        </button>
        <div v-if="showToken" class="mt-2 flex gap-2">
          <input
            v-model="token"
            data-testid="login-token"
            type="password"
            placeholder="WEB_ACCESS_TOKEN"
            class="flex-1 rounded-lg border border-neutral-200 px-3 py-1.5 text-xs focus:outline-none focus:border-[#0b57d0]"
            @keyup.enter="useToken"
          />
          <button type="button" class="px-3 rounded-lg bg-neutral-100 text-xs" :disabled="busy || !token.trim()" @click="useToken">
            进入
          </button>
        </div>
      </div>
    </div>
  </div>
</template>
