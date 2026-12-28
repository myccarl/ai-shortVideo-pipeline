<script setup lang="ts">
import { computed } from "vue";
import type { Brief, Media, Shot } from "@/api/brief";
import { tx, txServer } from "@/i18n";
import { modes, seconds, shotTypes, voices } from "./brief";
import BriefMedia from "./BriefMedia.vue";

const props = defineProps<{ result: Brief; media: Media[] }>();
const d = computed(() => props.result.draft);
const t = computed(() => props.result.timeline);
const f = computed(() => props.result.facts);
const breakdown = computed(() => [
  [tx("主片"), t.value.main_ms], [tx("价格卡"), t.value.card_ms],
  [tx("转场交叠"), -t.value.transition_ms], [tx("品牌片尾"), t.value.tail_ms],
] as const);
const frames = computed(() => d.value.shots.map((s: Shot) => props.media.find(
  m => m.media_id === s.media_id && m.grant_id === s.grant_id)));
const source = (id: string) => props.result.scope.find(g => g.id === id)?.source_id || id || "—";
</script>

<template>
  <section class="space-y-5" data-testid="brief-summary">
    <p v-if="result.historical" class="caution">{{ tx("该版只供查阅，不能据此制作。") }}</p>
    <div class="p-4 bg-neutral-50 border border-neutral-200 space-y-3">
      <div class="flex items-center flex-wrap gap-3">
        <span>{{ tx("计划总长") }}</span>
        <strong class="font-serif text-3xl tabular-nums" :class="t.over_ms ? 'text-rose-700' : 'text-gold-700'"
          data-testid="brief-total">{{ seconds(t.total_ms) }}</strong>
        <span class="text-neutral-600">{{ tx("约定") }} · {{ t.limit_ms ? seconds(t.limit_ms) : tx("待确认") }}</span>
        <b v-if="t.over_ms" class="text-rose-700">{{ tx("超出 {0}", [seconds(t.over_ms)]) }}</b>
      </div>
      <dl v-if="d.path === 'story'" class="grid gap-3 grid-cols-2 sm:grid-cols-4">
        <div v-for="[label, ms] in breakdown" :key="label" class="border-t border-neutral-300 pt-2">
          <dt class="hint">{{ label }}</dt><dd class="tabular-nums">{{ seconds(ms) }}</dd>
        </div>
      </dl>
    </div>
    <ul v-if="result.missing.length" class="caution" data-testid="brief-missing">
      <li v-for="item in result.missing" :key="item">{{ txServer(item) }}</li>
    </ul>
    <p v-for="item in result.warnings" :key="item" class="text-amber-700">{{ txServer(item) }}</p>
    <dl class="grid gap-4 grid-cols-2 md:grid-cols-3">
      <div><dt class="hint">{{ tx("适用门店") }}</dt><dd>{{ result.store_name }}</dd></div>
      <div><dt class="hint">{{ tx("主推内容") }}</dt><dd>{{ (d.path === 'existing' ? f.product : d.product || f.product) || '—' }}</dd></div>
      <div v-if="d.path === 'story'"><dt class="hint">{{ tx("目标顾客") }}</dt><dd>{{ d.audience || '—' }}</dd></div>
      <div>
        <dt class="hint">{{ tx("行动引导") }}</dt>
        <dd>{{ modes[d.mode] }}<template v-if="d.mode !== 'none'"> · {{ result.effective_cta || tx("无引导") }}</template></dd>
      </div>
      <div><dt class="hint">{{ tx("工单价格") }}</dt>
        <dd v-if="f.price_cny">¥{{ f.price_cny }} / {{ d.unit || '—' }} · {{ d.price_type === 'promo' ? tx("活动价") : d.price_type === 'regular' ? tx("日常价") : tx("待确认") }}</dd>
        <dd v-else>{{ tx("未提供，不出价格卡") }}</dd>
      </div>
      <div><dt class="hint">{{ tx("活动日期") }}</dt><dd>{{ [f.promo_start, f.promo_end].filter(Boolean).join(" – ") || "—" }}</dd></div>
      <div><dt class="hint">{{ tx("缺货或限制条件") }}</dt><dd>{{ d.conditions || '—' }}</dd></div>
      <div><dt class="hint">{{ tx("内部预算上限（元）") }}</dt><dd>{{ f.budget_cny || tx("待确认") }}</dd></div>
      <div v-if="d.path === 'story'"><dt class="hint">{{ tx("声音安排") }}</dt>
        <dd>{{ d.voice_mode ? voices[d.voice_mode] : tx("待确认") }} {{ d.voice_grant_id ? source(d.voice_grant_id) : '' }}</dd>
      </div>
    </dl>
    <p v-if="d.path === 'story' && d.moment">{{ tx("最想拍哪一幕") }} · {{ d.moment }}</p>
    <ul v-if="d.claims.length" class="space-y-1">
      <li v-for="(claim, i) in d.claims" :key="i">
        {{ tx("卖点 {0}", [i + 1]) }} · {{ claim.text }} · {{ claim.evidence }} {{ claim.grant_id ? source(claim.grant_id) : '' }}
      </li>
    </ul>
    <p v-if="d.path === 'existing'">
      {{ tx("已有成片来源") }} · {{ d.existing_ref || '—' }} · {{ source(d.existing_grant_id) }}
      · {{ !result.unverified && d.existing_verified && d.existing_grant_id ? tx("已核对") : tx("未核实") }}
    </p>
    <div v-else class="grid lg:grid-cols-3 gap-3">
      <article v-for="(s, i) in d.shots" :key="i" class="min-w-0 p-4 space-y-2 border border-neutral-200">
        <h3>{{ tx("镜头 {0}", [i + 1]) }} · {{ seconds(s.duration_ms) }}</h3>
        <BriefMedia v-if="frames[i]" :key="s.grant_id + s.media_id" :order-id="result.order_id" :item="frames[i]!" />
        <p>{{ s.source ? shotTypes[s.source] : tx("待选画面") }} · {{ source(s.grant_id) }}</p>
        <p class="hint" v-if="s.source === 'clip'">
          {{ seconds(s.trim_start_ms) }} – {{ seconds(s.trim_end_ms) }} ·
          {{ s.framing === 'fit' ? tx("保留全幅并补边") : s.framing === 'crop' ? tx("裁切铺满竖屏") : tx("原构图") }} ·
          {{ s.keep_audio ? tx("保留环境音") : tx("静音") }}
          <span v-if="s.trim_end_ms - s.trim_start_ms < s.duration_ms"> · {{ s.shortage === 'freeze' ? tx("同意定格尾帧补齐") : tx("拒绝补帧，停下核对") }}</span>
        </p>
        <p>{{ s.visual || '—' }}</p>
        <p v-if="d.voice_mode !== 'visual'">{{ tx("口播") }} · {{ s.narration || '—' }}</p>
        <p>{{ tx("屏幕字") }} · {{ s.caption || '—' }}</p>
      </article>
    </div>
    <div class="space-y-1">
      <h3>{{ tx("本单选用范围") }}</h3>
      <p v-if="!result.scope.length" class="hint">{{ tx("暂无选用素材") }}</p>
      <p v-for="g in result.scope" :key="g.id" class="hint">
        {{ g.name }} · {{ g.source_id }} · {{ g.evidence_ref || '—' }} · {{ g.expires_on || '—' }}
        · {{ g.effective.includes("production") ? tx("允许内部制作") : tx("缺少制作许可") }}
      </p>
    </div>
    <p v-if="d.opinions" class="hint">{{ tx("转录客户意见（仅内部）") }} · {{ d.opinions }}</p>
  </section>
</template>
