<script setup lang="ts">
import type { Source } from "@/api/commercial";
import { tx, txServer } from "@/i18n";
import { clock, missingNames, variantNames } from "./labels";

defineProps<{ source: Source }>();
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
    <div v-if="source.body_offer" class="text-xs">
      <p>{{ tx("正文价格与引导") }} · {{ source.body_offer.status === "verified" ? tx("已核实")
        : source.body_offer.status === "derived" ? tx("按记录推断，需复核") : tx("未核实") }}</p>
      <p>{{ [source.body_offer.price, source.body_offer.note, source.body_offer.cta].filter(Boolean).join(" · ") }}</p>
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
    <p v-for="(note, i) in source.warnings" :key="i" class="text-amber-700">{{ txServer(note) }}</p>
    <p class="text-xs text-neutral-500">{{ tx("来源摘要") }} · <code :title="source.fingerprint">{{ source.fingerprint.slice(0,16) }}</code></p>
  </div>
</template>
