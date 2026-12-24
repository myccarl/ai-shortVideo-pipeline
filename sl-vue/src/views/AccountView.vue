<script setup lang="ts">
import { tx, txServer } from "@/i18n";
import { onMounted, ref } from "vue";
import { changePassword, fetchUsage } from "@/api/accountApi";
import { extractApiError } from "@/api/webApi";
import UsageCharges from "@/components/UsageCharges.vue";
import { useAuthStore } from "@/stores/auth";
import type { Usage, UsageCharge } from "@/types/account";

const auth = useAuthStore();
const usage = ref<Usage | null>(null);
const charges = ref<UsageCharge[]>([]);
const oldPw = ref("");
const newPw = ref("");
const newPw2 = ref("");
const busy = ref(false);
const error = ref("");
const notice = ref("");

onMounted(async () => {
  try {
    const data = await fetchUsage();
    usage.value = data.usage;
    charges.value = data.charges;
  } catch (err) {
    error.value = extractApiError(err, tx("读取用量失败"));
  }
});

async function savePassword(): Promise<void> {
  error.value = "";
  notice.value = "";
  if (newPw.value !== newPw2.value) {
    error.value = tx("两次输入的新密码不一样");
    return;
  }
  busy.value = true;
  try {
    await changePassword(oldPw.value, newPw.value);
    oldPw.value = newPw.value = newPw2.value = "";
    notice.value = tx("密码已修改，其他设备上的登录已退出");
  } catch (err) {
    error.value = extractApiError(err, tx("修改失败"));
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <div class="max-w-3xl mx-auto space-y-5">
    <h1 class="font-serif text-[34px] leading-tight ">{{ tx("我的账号") }}</h1>
    <section v-if="auth.me" class="rounded-2xl bg-white border border-neutral-200 p-5 text-sm space-y-1">
      <div>
        <span class="text-neutral-500">{{ tx("账号：") }}</span>{{ auth.me.username }}
        <template v-if="auth.me.display_name !== auth.me.username">{{ tx("（{0}）", [txServer(auth.me.display_name)]) }}</template>
      </div>
      <div><span class="text-neutral-500">{{ tx("工作区：") }}</span>{{ txServer(auth.me.workspace.name) }}</div>
      <div v-if="auth.me.is_admin" class="text-neutral-500">{{ tx("管理员") }}</div>
    </section>

    <section class="rounded-2xl bg-white border border-neutral-200 p-5 space-y-3" data-testid="account-usage">
      <div class="flex items-baseline justify-between">
        <h2 class="font-serif ">{{ tx("本月用量") }}</h2>
        <span v-if="usage" class="text-sm">
          {{ tx("已用") }} <b>¥{{ usage.spent_cny.toFixed(2) }}</b>
          <template v-if="usage.budget_cny !== null"> {{ tx("/ 上限 ¥{0}（剩 ¥{1}）", [usage.budget_cny.toFixed(2), (usage.remaining_cny ?? 0).toFixed(2)]) }}</template>
          <template v-else>{{ tx("（不限额）") }}</template>
        </span>
      </div>
      <p class="text-xs text-neutral-500">
        {{ tx("开始生成时先按预估占用额度；带货视频做完后按实际花费结算，多占的会退回。额度用完后新的付费生成会被拒绝，请联系管理员。") }}
      </p>
      <UsageCharges :charges="charges" />
    </section>

    <section v-if="auth.me && !auth.me.via_token" class="rounded-2xl bg-white border border-neutral-200 p-5 space-y-3">
      <h2 class="font-serif ">{{ tx("修改密码") }}</h2>
      <div class="grid gap-2 max-w-sm">
        <input v-model="oldPw" type="password" autocomplete="current-password" :placeholder="tx('原密码')" class="rounded-lg border border-neutral-200 px-3 py-2 text-sm" />
        <input v-model="newPw" type="password" autocomplete="new-password" :placeholder="tx('新密码（至少 8 位，字母加数字）')" class="rounded-lg border border-neutral-200 px-3 py-2 text-sm" />
        <input v-model="newPw2" type="password" autocomplete="new-password" :placeholder="tx('再输一遍新密码')" class="rounded-lg border border-neutral-200 px-3 py-2 text-sm" />
        <button type="button" :disabled="busy || !oldPw || !newPw" class="justify-self-start px-4 py-1.5 rounded-lg bg-neutral-900 text-white text-sm disabled:opacity-60" @click="savePassword">
          {{ tx("修改密码") }}
        </button>
      </div>
    </section>
    <p v-if="error" class="text-sm text-red-600">{{ error }}</p>
    <p v-if="notice" class="text-sm text-emerald-700">{{ notice }}</p>
  </div>
</template>
