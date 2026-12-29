<script setup lang="ts">
import { tx, txServer } from "@/i18n";
import { computed, ref } from "vue";
import type { EffectJob } from "@/api/effectsApi";
import { buildAuthorizedAssetUrl } from "@/api/webApi";

const props = defineProps<{ job: EffectJob; busy?: boolean }>();
const emit = defineEmits<{ (e: "retry"): void; (e: "remove"): void; (e: "again"): void }>();
const asking = ref<"" | "retry" | "remove">("");
const working = computed(() => props.job.status === "queued" || props.job.status === "running");

function ask(what: "retry" | "remove"): void {
  if (asking.value === what || (what === "retry" && props.job.retry_cny === 0)) {
    asking.value = "";
    if (what === "retry") emit("retry");
    else emit("remove");
  } else asking.value = what;
}
</script>

<template>
  <article class="w-[210px] shrink-0 snap-start md:w-[240px]" :data-testid="`effect-job-${job.id}`">
    <div class="relative aspect-[3/4] overflow-hidden bg-neutral-900">
      <video v-if="job.video_url" :src="buildAuthorizedAssetUrl(job.video_url)" :poster="buildAuthorizedAssetUrl(job.image_urls[0])" controls loop playsinline preload="none" class="h-full w-full object-contain" />
      <template v-else>
        <img :src="buildAuthorizedAssetUrl(job.image_urls[0])" alt="" :class="['h-full w-full object-cover', working ? 'developing' : 'opacity-40']" />
        <span v-if="working" class="scan" />
        <span class="absolute inset-x-0 bottom-0 bg-gradient-to-t from-ink to-transparent px-4 pb-4 pt-14 text-sm text-white">{{ txServer(job.status_label) }}</span>
      </template>
    </div>
    <div class="mt-3 flex items-baseline justify-between gap-2">
      <h3 class="truncate text-base font-semibold text-white">{{ txServer(job.title) }}</h3>
      <span v-if="job.cost_cny" class="text-xs text-slate-400">¥{{ job.cost_cny.toFixed(2) }}</span>
    </div>
    <p v-if="job.error" class="mt-1 line-clamp-3 text-xs leading-5 text-rose-300" :title="txServer(job.error)">{{ txServer(job.error) }}</p>
    <p v-if="job.maybe_charged" class="mt-1 text-xs leading-5 text-amber-300">{{ tx("服务重启时它正在生成，模型那边可能已经计费。") }}</p>
    <p v-for="w in job.warnings" :key="w" class="mt-1 text-xs leading-5 text-amber-300">{{ txServer(w) }}</p>
    <div v-if="!working" class="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-sm text-slate-300">
      <a v-if="job.download_url" :href="buildAuthorizedAssetUrl(job.download_url)" download class="act">{{ tx("下载") }}</a>
      <button v-if="job.resumable" type="button" :disabled="busy" :class="['act', asking === 'retry' ? 'text-gold-200' : '']" data-testid="effect-retry" @click="ask('retry')">
        {{ job.retry_cny === 0 ? tx("取回结果") : asking === "retry" ? tx("确认再花 ¥{0}", [job.retry_cny.toFixed(2)]) : tx("重试 · ¥{0}", [job.retry_cny.toFixed(2)]) }}
      </button>
      <button type="button" class="act" @click="emit('again')">{{ tx("再做一条") }}</button>
      <button type="button" :disabled="busy" :class="['act', asking === 'remove' ? 'text-rose-300' : '']" data-testid="effect-remove" @click="ask('remove')">{{ asking === "remove" ? tx("确认删除") : tx("删除") }}</button>
    </div>
  </article>
</template>

<style scoped>
.act { padding: 4px 0; text-decoration: underline; text-decoration-color: rgba(255, 255, 255, 0.25); text-underline-offset: 4px; }
.act:hover { color: #fff; text-decoration-color: theme("colors.gold.300"); }
.developing { filter: brightness(0.55) saturate(0.6); }
.scan { position: absolute; inset: 0; background: linear-gradient(100deg, transparent 35%, rgba(214, 189, 136, 0.35) 50%, transparent 65%) 0 0 / 260% 100%; animation: scan 2.2s linear infinite; }
@keyframes scan { from { background-position: 130% 0; } to { background-position: -130% 0; } }
@media (prefers-reduced-motion: reduce) { .scan { animation: none; } }
</style>
