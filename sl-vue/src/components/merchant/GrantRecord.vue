<script setup lang="ts">
import { computed, ref } from "vue";
import { tx, txServer } from "@/i18n";
import type { Change, Grant, Purpose } from "@/api/merchant";
import { purposes, sourceNames } from "./desk";

const props = defineProps<{ grant: Grant; orderId: string }>();
const emit = defineEmits<{ save: [change: Change] }>();
const editing = ref(false);
const reason = ref("");
const targets = ref<Purpose[]>([]);
const removable = computed(() => {
  const g = props.grant;
  const given = { production: g.production, service: !!g.services.length, review: !!g.reviewers.length, showcase: g.showcase };
  return (Object.keys(given) as Purpose[]).filter(p => given[p] && !g.revoked.includes(p));
});
const label = (keys: Purpose[]) => keys.map(k => purposes[k]).join(" · ");
function withdraw() {
  if (!targets.value.length || !reason.value.trim()) return;
  emit("save", { orderId: props.orderId, grantId: props.grant.id, purposes: targets.value, reason: reason.value });
}
</script>

<template>
  <article class="border-l-2 border-neutral-300 bg-neutral-50 p-4 space-y-2" data-testid="grant-record">
    <div class="flex items-center justify-between gap-3 flex-wrap">
      <strong>{{ sourceNames[grant.kind] }} · {{ grant.name || grant.source_id }}</strong>
      <button v-if="removable.length && !editing" type="button" data-testid="grant-revoke" class="text-rose-700 underline underline-offset-4" @click="editing = true">{{ tx("撤回许可") }}</button>
    </div>
    <p class="hint">{{ tx("权属方") }} {{ grant.owner || '—' }} · {{ tx("授权凭证编号") }} {{ grant.evidence_ref || '—' }} · {{ tx("保留至") }} {{ grant.expires_on || '—' }}</p>
    <p v-if="grant.blocked_reason" class="text-amber-700">{{ txServer(grant.blocked_reason) }}</p>
    <p :class="grant.effective.length ? 'text-emerald-700' : 'text-neutral-500'">{{ tx("有效许可") }} · {{ label(grant.effective) || tx("暂无") }}</p>
    <p v-if="grant.effective.includes('service')">{{ tx("指定外部服务") }} · {{ grant.services.join(' / ') }}</p>
    <p v-if="grant.effective.includes('review')">{{ tx("客户审看") }} · {{ grant.reviewers.join(' / ') }}</p>
    <details class="hint">
      <summary>{{ tx("登记明细") }} · {{ grant.id }}</summary>
      <p>{{ grant.source_id }} {{ grant.source_digest }}</p>
      <p>{{ tx("指定外部服务") }} · {{ grant.services.join(' / ') || '—' }}</p>
      <p>{{ tx("客户审看") }} · {{ grant.reviewers.join(' / ') || '—' }}</p>
    </details>
    <div v-for="(w, i) in grant.withdrawals" :key="i" class="text-xs leading-6 text-rose-700">
      <p>{{ tx("已撤回") }} · {{ label(w.purposes) }} · {{ w.reason }} · {{ w.actor_id }} · {{ w.at }}</p>
      <p>{{ tx("受影响的审片") }} {{ w.affected_reviews.join(' / ') || '—' }} · {{ tx("待处理文件") }} {{ w.pending_files.join(' / ') || '—' }}</p>
    </div>
    <form v-if="editing" class="space-y-3 pt-2" @submit.prevent="withdraw">
      <p>{{ tx("选择要立即停止的用途，其他许可保留。") }}</p>
      <div class="flex gap-x-5 gap-y-2 flex-wrap">
        <label v-for="k in removable" :key="k" class="check">
          <input v-model="targets" type="checkbox" :name="'withdraw-' + k" :value="k" />{{ purposes[k] }}
        </label>
      </div>
      <label>{{ tx("撤回原因") }}<input v-model.trim="reason" required name="reason" maxlength="300" /></label>
      <div class="flex gap-3">
        <button data-testid="revoke-save" class="primary" type="submit" :disabled="!targets.length || !reason.trim()">{{ tx("确认撤回") }}</button>
        <button type="button" class="muted" @click="editing = false; targets = []; reason = ''">{{ tx("取消") }}</button>
      </div>
    </form>
  </article>
</template>
