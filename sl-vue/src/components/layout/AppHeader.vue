<script setup lang="ts">
import { ref } from "vue";
import { RouterLink } from "vue-router";
import { getWebToken, setWebToken } from "@/api/webApi";

const tokenOpen = ref(false);
const tokenInput = ref(getWebToken());
const hasToken = ref(Boolean(tokenInput.value));

function saveToken(): void {
  setWebToken(tokenInput.value);
  hasToken.value = Boolean(tokenInput.value.trim());
  tokenOpen.value = false;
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

    <nav class="flex items-center gap-4 text-sm">
      <RouterLink to="/" class="text-neutral-700 hover:text-neutral-900 transition-colors">项目列表</RouterLink>
      <RouterLink to="/projects/new" class="text-[#0b57d0] hover:text-[#0b57d0] font-medium transition-colors">
        新建项目
      </RouterLink>
      <RouterLink to="/characters" class="text-neutral-700 hover:text-neutral-900 transition-colors">角色库</RouterLink>
      <RouterLink to="/ecom" class="text-neutral-700 hover:text-neutral-900 transition-colors">带货视频</RouterLink>
      <RouterLink to="/tools" class="text-neutral-500 hover:text-neutral-800 transition-colors">画布入口</RouterLink>
      <RouterLink to="/sessions" class="text-neutral-500 hover:text-neutral-800 transition-colors">会话历史</RouterLink>

      <button
        type="button"
        class="px-2.5 py-1 rounded-lg text-xs border transition-colors"
        :class="
          hasToken
            ? 'bg-emerald-50 border-emerald-200 text-emerald-700'
            : 'bg-neutral-100 border-neutral-200 text-neutral-700 hover:border-neutral-300'
        "
        @click="tokenOpen = !tokenOpen"
      >
        {{ hasToken ? "令牌已配" : "访问令牌" }}
      </button>
    </nav>

    <!-- Token quick config popover -->
    <div
      v-if="tokenOpen"
      class="absolute right-5 top-14 z-50 w-80 rounded-xl bg-white border border-neutral-200 shadow-2xl p-4 space-y-2.5"
    >
      <div class="text-xs font-medium text-neutral-800">配置 WEB_ACCESS_TOKEN（可选）</div>
      <p class="text-[11px] text-neutral-500">
        后端设置了 WEB_ACCESS_TOKEN 时填写；本机无鉴权模式留空即可。
      </p>
      <input
        v-model="tokenInput"
        type="password"
        placeholder="输入 Bearer Token..."
        class="w-full rounded-lg bg-white border border-neutral-200 px-3 py-1.5 text-xs text-neutral-900 focus:outline-none focus:border-[#0b57d0]"
        @keyup.enter="saveToken"
      />
      <div class="flex justify-end gap-2">
        <button
          type="button"
          class="px-2.5 py-1 rounded bg-neutral-100 text-xs text-neutral-700"
          @click="tokenOpen = false"
        >
          取消
        </button>
        <button
          type="button"
          class="px-3 py-1 rounded bg-[#0b57d0] hover:bg-[#0842a0] text-xs text-white"
          @click="saveToken"
        >
          保存
        </button>
      </div>
    </div>
  </header>
</template>
