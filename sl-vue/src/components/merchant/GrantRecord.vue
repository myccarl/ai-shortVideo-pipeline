<script setup lang="ts">
import { computed, ref } from "vue";
import { tx, txServer } from "@/i18n";
import type { Change, Grant, Purpose } from "@/api/merchant";
import { purposes, sourceNames } from "./desk";

const props = defineProps<{ grant: Grant; orderId: string; readonly: boolean }>();
const emit = defineEmits<{ save: [change: Change] }>();
const editing = ref<"revoke" | "detach" | null>(null);
const canDetach = computed(() => props.grant.selected && props.grant.removable && !props.readonly);
const reason = ref("");
const targets = ref<Purpose[]>([]);
const revocable = computed(() => {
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
      <div class="flex flex-wrap items-center gap-2">
        <span v-if="grant.selected" data-testid="grant-selected" class="text-xs text-gold-700">{{ tx("本次选用") }}</span>
        <span v-else data-testid="grant-history" class="hint">{{ tx("历史记录") }}</span>
        <strong>{{ sourceNames[grant.kind] }} · {{ grant.name || grant.source_id }}</strong>
      </div>
      <div v-if="!editing" class="flex flex-wrap gap-3">
        <button v-if="canDetach" type="button" data-testid="grant-detach" class="underline underline-offset-4" @click="editing = 'detach'">{{ tx("移出本次制作") }}</button>
        <button v-if="revocable.length" type="button" data-testid="grant-revoke" class="text-rose-700 underline underline-offset-4" @click="editing = 'revoke'">{{ tx("撤回许可") }}</button>
      </div>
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
    <div v-if="editing === 'detach' && canDetach" class="caution space-y-3">
      <p>{{ tx("移出后保留历史记录，原许可不会撤回。再次使用这份素材需重新登记。") }}</p>
      <div class="flex flex-wrap gap-3">
        <button type="button" class="primary" data-testid="detach-confirm"
          @click="emit('save', { orderId, grantId: grant.id, detach: true })">{{ tx("确认移出") }}</button>
        <button type="button" class="muted" data-testid="detach-cancel" @click="editing = null">{{ tx("取消") }}</button>
      </div>
    </div>
    <form v-else-if="editing === 'revoke'" class="space-y-3 pt-2" @submit.prevent="withdraw">
      <p>{{ tx("选择要立即停止的用途，其他许可保留。") }}</p>
      <p v-if="grant.selected" class="hint">{{ tx("撤回许可后，素材仍在本次选用清单中。") }}</p>
      <div class="flex gap-x-5 gap-y-2 flex-wrap">
        <label v-for="k in revocable" :key="k" class="check">
          <input v-model="targets" type="checkbox" :name="'withdraw-' + k" :value="k" />{{ purposes[k] }}
        </label>
      </div>
      <label>{{ tx("撤回原因") }}<input v-model.trim="reason" required name="reason" maxlength="300" /></label>
      <div class="flex flex-wrap gap-3">
        <button data-testid="revoke-save" class="primary" type="submit" :disabled="!targets.length || !reason.trim()">{{ tx("确认撤回") }}</button>
        <button type="button" class="muted" @click="editing = null; targets = []; reason = ''">{{ tx("取消") }}</button>
      </div>
    </form>
  </article>
</template>
