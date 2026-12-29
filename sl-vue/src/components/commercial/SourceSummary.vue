<script setup lang="ts">
import { computed, ref, watch } from "vue";
import type { Source } from "@/api/commercial";
import { tx, txServer } from "@/i18n";
import { clock, missingNames, priceNotice, variantNames } from "./labels";

const props = defineProps<{ source: Source; interactive?: boolean }>();
const emit = defineEmits<{ reviewed: [value: boolean] }>();
const checked = ref<string[]>([]);
const offers = computed(() => props.source.body_offers?.length ? props.source.body_offers :
  props.source.body_offer ? [props.source.body_offer] : []);
// Earlier snapshots have no itemised comparison. Keep all recorded lines,
// including the opening title, without inferring prices or shot numbers.
const historical = computed(() => {
  const source = props.source;
  if (source.price_evidence) return [];
  const rows = source.shots.filter(s => s.onscreen_text && s.onscreen_status && s.onscreen_status !== "unknown")
    .map(s => ({ shot: s.shot_id, text: s.onscreen_text!, status: s.onscreen_status }));
  const recorded = new Set(rows.flatMap(row => row.text.split("\n")));
  for (const text of source.body_lines ?? []) {
    if (text && !recorded.has(text)) rows.push({ shot: "", text, status: source.body_offer?.status });
  }
  return rows;
});
const warnings = computed(() => {
  const linked = new Set(props.source.price_evidence?.map(e => e.warning));
  return props.source.warnings.filter(note => !linked.has(note));
});
const reviewCount = computed(() => warnings.value.length +
  (props.source.price_evidence ?? []).filter(e => e.comparison !== "matched").length);
watch(() => props.source, () => { checked.value = []; });
watch([() => props.source, checked], () => {
  if (props.interactive) emit("reviewed", checked.value.length === reviewCount.value);
}, { immediate: true });
</script>

<template>
  <div class="space-y-2 text-sm min-w-0" style="overflow-wrap: anywhere">
    <div class="flex flex-wrap items-center gap-2">
      <b class="text-gold-700">{{ variantNames[source.variant] }}</b>
      <time class="font-mono">{{ clock(source.duration_ms) }}</time>
      <span v-for="item in [source.has_audio ? tx('有声') : tx('静音'), source.has_card ? tx('含价格卡') : '',
        source.has_brand ? (source.brand?.kit_name || tx('含品牌')) : ''].filter(Boolean)"
        :key="item" class="border border-neutral-200 px-2 py-1 text-xs">{{ item }}</span>
    </div>
    <div v-if="source.job_id" class="text-xs space-y-1" data-testid="canvas-titles">
      <p v-if="source.order_title">{{ tx("工单商品") }} · {{ source.order_title }}</p>
      <p v-if="source.brief_title">{{ tx("简报商品") }} · {{ source.brief_title }}</p>
      <p v-if="source.catalog_title">{{ tx("商品库名称") }} · {{ source.catalog_title }}</p>
      <p>{{ tx("任务标题") }} · {{ source.title }}</p>
      <p>{{ tx("实际制作标题") }} · {{ source.production_title || tx("未核实") }}</p>
    </div>
    <div v-if="source.price_evidence?.length" class="text-xs space-y-2" data-testid="canvas-price-evidence">
      <b>{{ tx("金额、单位与适用条件") }}</b>
      <div v-for="(row, i) in source.price_evidence" :key="i" class="border-l-2 pl-2"
        :class="row.comparison === 'matched' ? 'border-neutral-300' : 'border-amber-500'">
        <p>{{ [row.shot_id, txServer(row.origin)].filter(Boolean).join(" · ") }}
          · {{ row.status === 'verified' ? tx("有制作记录") : row.status === 'derived' ? tx("按记录推断，需复核") : tx("未核实") }}</p>
        <p class="font-medium whitespace-pre-line">{{ row.text }}</p>
        <p v-if="row.amounts.length">{{ tx("金额") }} · {{ row.amounts.join(" / ") }}</p>
        <p v-if="row.warning" class="text-amber-700">{{ priceNotice(row.warning) }}</p>
        <p v-if="row.comparison === 'matched'">{{ tx("与工单一致") }}</p>
        <label v-else-if="interactive" class="flex items-center gap-2 text-amber-700">
          <input v-model="checked" type="checkbox" :value="'price'+i" data-testid="canvas-review" />
          {{ tx("我已对照工单核实这条原文") }}
        </label>
        <p v-else class="text-amber-700">{{ tx("需人工对照工单") }}</p>
      </div>
    </div>
    <div v-for="(row, i) in historical" :key="i" class="text-xs" data-testid="canvas-historical-line">
      <p>{{ row.shot }} {{ tx("成片屏幕字") }} · {{ row.status === "verified" ? tx("有绘制记录")
        : row.status === "derived" ? tx("按记录推断，需复核") : tx("未核实") }} · {{ tx("需人工对照工单") }}</p>
      <p class="whitespace-pre-line">{{ row.text }}</p>
    </div>
    <div v-for="(offer, i) in offers" :key="i" class="text-xs">
      <p>{{ tx("正文价格与引导") }} · {{ offer.status === "verified" ? tx("有绘制记录")
        : offer.status === "derived" ? tx("按记录推断，需复核") : tx("未核实") }}</p>
      <p>{{ [offer.price, offer.note, offer.cta].filter(Boolean).join(" · ") }}</p>
    </div>
    <div v-if="source.card" class="text-xs">
      <p>{{ tx("价格卡") }}</p>
      <p>{{ [source.card.name, source.card.price, source.card.note, source.card.cta].filter(Boolean).join(" · ") }}</p>
      <p v-for="(point, index) in source.card.points" :key="index">{{ point.key }} {{ point.text }}</p>
    </div>
    <div v-if="source.mode === 'whole'" class="text-amber-700">{{ tx("仅整片可用，可播放和上传新版。无可靠分镜，不拆镜。") }}</div>
    <div v-else>
      {{ tx("可查看 {0} 个镜头的来源并定位成片。", [source.shots.length]) }}
      <p v-if="source.shots.some(s => !s.source_verified)" class="text-amber-700">
        {{ tx("部分轨道来源未核实，时间定位不代表素材已核实。") }}</p>
      <p v-for="shot in source.shots.filter(s => s.missing.length)" :key="shot.shot_id" class="text-amber-700">
        {{ shot.shot_id }} · {{ tx("缺失，相关操作已锁定") }} · {{ missingNames(shot.missing) }}
      </p>
    </div>
    <div v-for="(note, i) in warnings" :key="i" class="text-amber-700">
      <label v-if="interactive" class="flex items-center gap-2">
        <input v-model="checked" type="checkbox" :value="'warning'+i" data-testid="canvas-review" />
        <span>{{ tx("已核对") }} · {{ txServer(note) }}</span>
      </label>
      <p v-else>{{ txServer(note) }}</p>
    </div>
    <p class="text-xs text-neutral-500">{{ tx("来源摘要") }} · <code :title="source.fingerprint">{{ source.fingerprint.slice(0,16) }}</code></p>
  </div>
</template>
