<script setup lang="ts">
import { tx, txServer } from "@/i18n";
import { computed, onMounted, reactive, ref } from "vue";
import {
  confirmCharge,
  createAccount,
  createWorkspace,
  listAccounts,
  listWorkspaces,
  updateAccount,
  updateWorkspace,
  workspaceCharges,
} from "@/api/accountApi";
import { extractApiError } from "@/api/webApi";
import UsageCharges from "@/components/UsageCharges.vue";
import ApprovalPanel from "@/components/ApprovalPanel.vue";
import SelectionReport from "@/components/SelectionReport.vue";
import { useAuthStore } from "@/stores/auth";
import type { Account, UsageCharge, Workspace } from "@/types/account";
import type { ChargeResult, TakeStep } from "@/types/web";
import { stepText } from "@/utils/takeStep";

const auth = useAuthStore();
const workspaces = ref<Workspace[]>([]);
const accounts = ref<Account[]>([]);
const month = ref("");
const error = ref("");
const notice = ref("");
const busy = ref(false);

const budgets = reactive<Record<string, string>>({});
const savingBudgetId = ref("");
let pendingBudget: number | null | undefined;
const openCharges = ref("");
const charges = ref<UsageCharge[]>([]);

const newWs = reactive({ name: "", budget: "" });
const newUser = reactive({ username: "", display_name: "", password: "", workspace_id: "", is_admin: false });

const wsName = computed(() => Object.fromEntries(workspaces.value.map((w) => [w.id, w.name])));

function flash(msg: string): void {
  notice.value = msg;
  error.value = "";
}

async function load(): Promise<void> {
  try {
    const data = await listWorkspaces();
    workspaces.value = data.workspaces;
    month.value = data.month;
    for (const w of data.workspaces) {
      if (w.id !== savingBudgetId.value) {
        budgets[w.id] = w.monthly_budget_cny === null ? "" : String(w.monthly_budget_cny);
      }
    }
    accounts.value = await listAccounts();
    if (!newUser.workspace_id) newUser.workspace_id = data.workspaces.find((w) => !w.is_default)?.id ?? "default";
  } catch (err) {
    error.value = extractApiError(err, tx("读取失败"));
  }
}

onMounted(load);

async function run(fn: () => Promise<unknown>, done: string): Promise<void> {
  busy.value = true;
  error.value = "";
  notice.value = "";
  try {
    await fn();
    await load();
    flash(done);
  } catch (err) {
    error.value = extractApiError(err, tx("操作失败"));
  } finally {
    busy.value = false;
  }
}

function budgetValue(raw: string | undefined): number | null {
  if (raw === "") return null;
  // NaN and Infinity become JSON null, which explicitly removes a workspace cap.
  const value = raw?.trim();
  if (!value || !/^\d+(?:\.\d{1,2})?$/.test(value) || Number(value) > 1_000_000) {
    throw new Error(tx("每月额度请输入 0 到 1000000 之间的数字，最多两位小数。清空输入框表示不限额。"));
  }
  return Number(value);
}

function addWorkspace(): Promise<void> {
  return run(async () => {
    const w = await createWorkspace(newWs.name, budgetValue(newWs.budget));
    newWs.name = "";
    newWs.budget = "";
    newUser.workspace_id = w.id;
  }, tx("已新建客户，下一步给它开账号"));
}

async function saveBudget(w: Workspace): Promise<void> {
  if (busy.value && savingBudgetId.value !== w.id) return;
  // Enter can fire while PATCH is pending. Keep
  // only the latest validated intent; null is an explicit clear, not idle.
  try {
    pendingBudget = budgetValue(budgets[w.id]);
  } catch (err) {
    notice.value = "";
    error.value = extractApiError(err, tx("操作失败"));
    return;
  }
  if (savingBudgetId.value) return;
  savingBudgetId.value = w.id;
  busy.value = true;
  error.value = "";
  notice.value = "";
  try {
    while (pendingBudget !== undefined) {
      const amount: number | null = pendingBudget;
      pendingBudget = undefined;
      // Only our own successful PATCH can advance queued edits. A list refresh
      // could silently rebase an old clear onto a different admin's new cap.
      const saved = await updateWorkspace(w.id, { monthly_budget_cny: amount, budget_version: w.budget_version });
      w.monthly_budget_cny = saved.monthly_budget_cny;
      w.budget_version = saved.budget_version;
      if (pendingBudget === amount) break;
    }
    if (!error.value) flash(tx("已保存「{0}」的每月额度", [txServer(w.name)]));
  } catch (err) {
    if ((err as { response?: { status?: number } })?.response?.status === 409) {
      savingBudgetId.value = "";
      await load();
    }
    error.value = extractApiError(err, tx("保存失败，请刷新后核对额度"));
  } finally {
    pendingBudget = undefined;
    savingBudgetId.value = "";
    busy.value = false;
  }
}

function toggleWorkspace(w: Workspace): Promise<void> {
  if (!w.disabled && !confirm(tx("停用「{0}」？它的所有账号会立即退出，且不能再登录。", [txServer(w.name)]))) return Promise.resolve();
  return run(() => updateWorkspace(w.id, { disabled: !w.disabled }), w.disabled ? tx("已启用") : tx("已停用"));
}

async function showCharges(w: Workspace): Promise<void> {
  if (openCharges.value === w.id) {
    openCharges.value = "";
    return;
  }
  try {
    charges.value = (await workspaceCharges(w.id)).charges;
    openCharges.value = w.id;
  } catch (err) {
    error.value = extractApiError(err, tx("读取明细失败"));
  }
}

function confirmStep(w: Workspace, c: UsageCharge, r: TakeStep, result: ChargeResult): Promise<void> {
  const sum = r.amount_cny.toFixed(2);
  const question = result === "refunded"
    ? tx("供应商没有收取或已退回这 ¥{0}？确认后释放预占，不能改判。", [sum])
    : tx("供应商已收取这 ¥{0}？确认后按此结算，不能改判。", [sum]);
  if (!confirm(`${stepText(r)}\n\n${question}`)) return Promise.resolve();
  const show = (data: { charges: UsageCharge[] }) => {
    if (openCharges.value === w.id) charges.value = data.charges; // 等结果时可能已点开另一个客户
  };
  return run(async () => {
    try {
      show(await confirmCharge(w.id, c.ref_id, r.id, result));
    } catch (err) {
      show(await workspaceCharges(w.id)); // 可能已被另一位管理员确认，累计也要重读
      await load();
      throw err;
    }
  }, result === "refunded" ? tx("已确认退款，¥{0} 已释放", [sum]) : tx("已确认扣费，¥{0} 已结算", [sum]));
}

function addUser(): Promise<void> {
  return run(async () => {
    await createAccount({ ...newUser });
    newUser.username = "";
    newUser.display_name = "";
    newUser.password = "";
    newUser.is_admin = false;
  }, tx("账号已开通，把账号和密码告诉对方即可登录"));
}

function resetPassword(a: Account): Promise<void> {
  const pw = prompt(tx("给 {0} 设一个新密码（至少 8 位，字母加数字）：", [a.username]));
  if (!pw) return Promise.resolve();
  return run(() => updateAccount(a.id, { password: pw }), tx("已重置 {0} 的密码，它在所有设备上已退出", [a.username]));
}

function toggleUser(a: Account): Promise<void> {
  return run(() => updateAccount(a.id, { disabled: !a.disabled }), a.disabled ? tx("已启用") : tx("已停用，已退出所有设备"));
}
</script>

<template>
  <div class="max-w-5xl mx-auto space-y-5">
    <div>
      <h1 class="font-serif text-[34px] leading-tight ">{{ tx("客户管理") }}</h1>
      <p class="text-sm text-neutral-500 mt-1">
        {{ tx("每个客户一个工作区，数据互相看不到。每月额度按实际调用花费计算（{0}），最多两位小数，留空表示不限额。", [month]) }}
      </p>
    </div>
    <p v-if="!auth.me?.is_admin" class="text-sm text-red-600">{{ tx("只有管理员能打开这个页面。") }}</p>
    <p v-if="error" data-testid="admin-error" class="text-sm text-red-600">{{ error }}</p>
    <p v-if="notice" data-testid="admin-notice" class="text-sm text-emerald-700">{{ notice }}</p>
    <ApprovalPanel v-if="auth.me?.is_admin && workspaces.length" :workspaces="workspaces" />
    <SelectionReport v-if="auth.me?.is_admin && workspaces.length" :workspaces="workspaces" />

    <section class="rounded-2xl bg-white border border-neutral-200 p-5 space-y-3">
      <h2 class="font-serif ">{{ tx("客户（工作区）") }}</h2>
      <table class="w-full text-sm" data-testid="admin-workspaces">
        <thead>
          <tr class="text-left text-xs text-neutral-500 border-b border-neutral-100">
            <th class="py-1.5 font-normal">{{ tx("名称") }}</th>
            <th class="py-1.5 font-normal">{{ tx("账号数") }}</th>
            <th class="py-1.5 font-normal">{{ tx("本月已用") }}</th>
            <th class="py-1.5 font-normal">{{ tx("每月额度（元）") }}</th>
            <th class="py-1.5 font-normal"></th>
          </tr>
        </thead>
        <tbody>
          <template v-for="w in workspaces" :key="w.id">
            <tr class="border-b border-neutral-50" :class="w.disabled ? 'text-neutral-400' : ''">
              <td class="py-2">
                {{ txServer(w.name) }}
                <a v-if="auth.merchantAccess && !w.disabled && w.id === auth.me?.workspace.id"
                  data-testid="merchant-entry" href="/merchant" class="ml-2 text-gold-600 underline underline-offset-4">{{ tx("商家空间") }}</a>
                <span v-if="w.is_default" class="text-xs text-neutral-400">{{ tx("（默认，原有数据都在这里）") }}</span>
                <span v-if="w.disabled" class="text-xs text-red-500">{{ tx("已停用") }}</span>
              </td>
              <td class="py-2">{{ w.members }}</td>
              <td class="py-2 tabular-nums">
                <button type="button" class="underline decoration-dotted" @click="showCharges(w)">¥{{ (w.spent_cny ?? 0).toFixed(2) }}</button>
              </td>
              <td class="py-2">
                <div class="flex items-center gap-1.5">
                  <input
                    v-model="budgets[w.id]"
                    :data-testid="`budget-${w.id}`"
                    :disabled="busy && savingBudgetId !== w.id"
                    inputmode="decimal"
                    :placeholder="tx('不限额')"
                    class="w-24 rounded border border-neutral-200 px-2 py-1 text-sm"
                    @keyup.enter="saveBudget(w)"
                  />
                  <button type="button" class="text-xs text-blue-700" :disabled="busy" @click="saveBudget(w)">{{ tx("保存") }}</button>
                </div>
              </td>
              <td class="py-2 text-right">
                <button v-if="!w.is_default" type="button" class="text-xs text-neutral-500 hover:text-red-600" :disabled="busy" @click="toggleWorkspace(w)">
                  {{ w.disabled ? tx("启用") : tx("停用") }}
                </button>
              </td>
            </tr>
            <tr v-if="openCharges === w.id">
              <td colspan="5" class="bg-neutral-50 px-3 py-2"><UsageCharges :charges="charges" confirmable :busy="busy" @confirm="(c, r, result) => confirmStep(w, c, r, result)" /></td>
            </tr>
          </template>
        </tbody>
      </table>
      <form class="flex flex-wrap items-center gap-2 pt-2" @submit.prevent="addWorkspace">
        <input v-model="newWs.name" data-testid="ws-name" :placeholder="tx('客户名称，例如：满杯奶茶')" class="rounded-lg border border-neutral-200 px-3 py-1.5 text-sm" />
        <input v-model="newWs.budget" data-testid="ws-budget" inputmode="decimal" :placeholder="tx('每月额度（元，可留空）')" class="w-44 rounded-lg border border-neutral-200 px-3 py-1.5 text-sm" />
        <button type="submit" data-testid="ws-create" :disabled="busy || !newWs.name.trim()" class="px-3 py-1.5 rounded-lg bg-neutral-900 text-white text-sm disabled:opacity-60">{{ tx("新建客户") }}</button>
      </form>
    </section>

    <section class="rounded-2xl bg-white border border-neutral-200 p-5 space-y-3">
      <h2 class="font-serif ">{{ tx("账号") }}</h2>
      <table class="w-full text-sm" data-testid="admin-accounts">
        <thead>
          <tr class="text-left text-xs text-neutral-500 border-b border-neutral-100">
            <th class="py-1.5 font-normal">{{ tx("账号") }}</th>
            <th class="py-1.5 font-normal">{{ tx("工作区") }}</th>
            <th class="py-1.5 font-normal">{{ tx("最近登录") }}</th>
            <th class="py-1.5 font-normal"></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="a in accounts" :key="a.id" class="border-b border-neutral-50" :class="a.disabled ? 'text-neutral-400' : ''">
            <td class="py-2">
              {{ a.username }} <span class="text-neutral-500">{{ a.display_name !== a.username ? tx("（{0}）", [txServer(a.display_name)]) : "" }}</span>
              <span v-if="a.is_admin" class="ml-1 text-xs rounded bg-amber-50 text-amber-700 px-1.5">{{ tx("管理员") }}</span>
              <span v-if="a.disabled" class="ml-1 text-xs text-red-500">{{ tx("已停用") }}</span>
            </td>
            <td class="py-2">{{ txServer(wsName[a.workspace_id] ?? a.workspace_name) }}</td>
            <td class="py-2 text-neutral-500">{{ a.last_login_at ? a.last_login_at.slice(0, 16).replace("T", " ") : tx("从未") }}</td>
            <td class="py-2 text-right space-x-3">
              <button type="button" class="text-xs text-blue-700" :disabled="busy" @click="resetPassword(a)">{{ tx("重置密码") }}</button>
              <button v-if="a.id !== auth.me?.user_id" type="button" class="text-xs text-neutral-500 hover:text-red-600" :disabled="busy" @click="toggleUser(a)">
                {{ a.disabled ? tx("启用") : tx("停用") }}
              </button>
            </td>
          </tr>
          <tr v-if="!accounts.length">
            <td colspan="4" class="py-3 text-center text-neutral-400">{{ tx("还没有账号") }}</td>
          </tr>
        </tbody>
      </table>
      <form class="grid sm:grid-cols-6 gap-2 pt-2" @submit.prevent="addUser">
        <input v-model="newUser.username" data-testid="user-username" autocomplete="off" :placeholder="tx('账号名（小写字母/数字）')" class="sm:col-span-2 rounded-lg border border-neutral-200 px-3 py-1.5 text-sm" />
        <input v-model="newUser.display_name" :placeholder="tx('显示名（可选）')" class="rounded-lg border border-neutral-200 px-3 py-1.5 text-sm" />
        <input v-model="newUser.password" data-testid="user-password" type="password" autocomplete="new-password" :placeholder="tx('初始密码')" class="rounded-lg border border-neutral-200 px-3 py-1.5 text-sm" />
        <select v-model="newUser.workspace_id" data-testid="user-workspace" class="rounded-lg border border-neutral-200 px-2 py-1.5 text-sm">
          <option v-for="w in workspaces" :key="w.id" :value="w.id">{{ txServer(w.name) }}</option>
        </select>
        <button type="submit" data-testid="user-create" :disabled="busy || !newUser.username || !newUser.password" class="px-3 py-1.5 rounded-lg bg-neutral-900 text-white text-sm disabled:opacity-60">{{ tx("开通账号") }}</button>
        <label class="sm:col-span-6 flex items-center gap-2 text-xs text-neutral-600">
          <input v-model="newUser.is_admin" type="checkbox" /> {{ tx("设为管理员（能管理所有客户、账号和额度，只给自己人）") }}
        </label>
      </form>
    </section>
  </div>
</template>
