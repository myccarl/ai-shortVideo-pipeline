<script setup lang="ts">
import { locale, tx, txServer } from "@/i18n";
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { storyCatalog, type StoryCatalog, deleteEffect, fetchEffectCatalog, listEffectJobs, retryEffect, type EffectCatalog, type EffectJob } from "@/api/effectsApi";
import { extractApiError } from "@/api/webApi";
import EffectJobCard from "@/components/effects/EffectJobCard.vue";
import SnapTrip from "@/components/effects/SnapTrip.vue";
import { buildAuthorizedAssetUrl } from "@/api/webApi";
import EffectMaker from "@/components/effects/EffectMaker.vue";
import { effectMedia } from "@/components/effects/media";
import LoopClip from "@/components/home/LoopClip.vue";
import { useAuthStore } from "@/stores/auth";

const route = useRoute();
const router = useRouter();
const auth = useAuthStore();
const catalog = ref<EffectCatalog | null>(null);
const stories = ref<StoryCatalog>();
const trip = computed(() => route.query.use === "snap-trip");
function visit(id = "") {
  void router.push({name: "effects", query: {use: "snap-trip", ...(id ? {story: id} : {})}});
}
const jobs = ref<EffectJob[]>([]);
const category = ref("");
const error = ref("");
const busy = ref("");
const again = ref<EffectJob | null>(null);
const mine = ref<HTMLElement>();
let timer: ReturnType<typeof setTimeout> | undefined;
let gone = false;

// 全部展示时放大的四格，正好铺满每一行
const LARGE = new Set(["neon", "embers", "burn", "cold_mist"]);
const shown = computed(() => (catalog.value?.templates ?? []).filter((t) => !category.value || t.category === category.value));
// 打开哪个模板写在地址里：首页能直接带过来，后退就是关掉
const open = computed(() => catalog.value?.templates.find((t) => t.id === route.query.use) ?? null);

function show(id: string, from: EffectJob | null = null): void {
  again.value = from;
  void router.push({ name: "effects", query: { use: id } });
}
function close(): void {
  again.value = null;
  void router.replace({ name: "effects" });
}

async function loadJobs(): Promise<void> {
  clearTimeout(timer);
  try {
    const before = new Set(jobs.value.filter((j) => j.status === "queued" || j.status === "running").map((j) => j.id));
    jobs.value = await listEffectJobs();
    stories.value = await storyCatalog();
    if (jobs.value.some((j) => before.has(j.id) && j.status === "done")) void auth.load();
  } catch (e) {
    error.value = extractApiError(e);
  }
  if (!gone && !trip.value && (stories.value?.jobs.some(j => j.running) || jobs.value.some((j) => j.status === "queued" || j.status === "running"))) timer = setTimeout(() => void loadJobs(), 3000);
}
async function made(job: EffectJob): Promise<void> {
  jobs.value = [job, ...jobs.value];
  close();
  void loadJobs();
  await nextTick();
  mine.value?.scrollIntoView?.({ behavior: "smooth", block: "start" });
}
async function act(job: EffectJob, work: () => Promise<unknown>): Promise<void> {
  busy.value = job.id;
  error.value = "";
  try {
    await work();
  } catch (e) {
    error.value = extractApiError(e);
  }
  await loadJobs();
  busy.value = "";
}

onMounted(async () => {
  try {
    catalog.value = await fetchEffectCatalog();
  } catch (e) {
    error.value = extractApiError(e);
  }
  await loadJobs();
});
onBeforeUnmount(() => { gone = true; clearTimeout(timer); });
watch(() => route.query.use, (id) => { if (!id) { again.value = null; void loadJobs(); } });
</script>

<template>
  <SnapTrip v-if="trip && stories" :key="String(route.query.story || 'new')" :data="stories"
    :id="String(route.query.story || '')" @close="close" @open="visit"/>
  <div v-else class="pb-20">
    <header class="px-5 pb-7 pt-10 md:px-8 md:pb-9 md:pt-14">
      <h1 :class="['font-serif font-medium text-white', locale === 'en' ? 'text-[clamp(46px,7vw,108px)] leading-[0.95] tracking-[-0.02em]' : 'text-[clamp(44px,7.6vw,116px)] leading-[1.05]']">{{ tx("一张图，就能动起来") }}</h1>
      <p class="mt-4 max-w-[52ch] text-lg leading-8 text-slate-300">{{ tx("选一个效果，放一张图，几分钟后拿到一段视频。") }}</p>
    </header>

    <p v-if="error" role="alert" class="mx-5 mb-6 border-l-2 border-rose-400 pl-3 text-sm text-rose-300 md:mx-8">{{ txServer(error) }}</p>

    <section v-if="jobs.length || stories?.jobs.length" ref="mine" class="scroll-mt-6 px-5 pb-10 md:px-8" data-testid="effect-jobs">
      <h2 class="mb-4 font-serif text-2xl font-medium text-white">{{ tx("我的短片") }}</h2>
      <div class="row flex snap-x gap-4 overflow-x-auto pb-3">
        <button v-for="j in stories?.jobs" :key="j.id" class="w-44 shrink-0 snap-start text-left" @click="visit(j.id)">
          <img :src="buildAuthorizedAssetUrl(j.cover)" alt="" class="aspect-[9/14] w-full object-cover"/>
          <b class="mt-3 block text-white">{{ tx('响指旅行') }} {{ j.example ? '· ' + tx('低一点点') : '' }}</b>
          <span class="text-sm text-white underline underline-offset-4">{{ txServer(j.status) }} · {{ tx('继续编辑') }} →</span>
        </button>
        <EffectJobCard
          v-for="j in jobs" :key="j.id" :job="j" :busy="busy === j.id"
          @again="show(j.template_id, j)" @retry="act(j, () => retryEffect(j.id, j.retry_cny))" @remove="act(j, () => deleteEffect(j.id))"
        />
      </div>
    </section>

    <template v-if="catalog">
      <div class="tabs sticky top-0 z-20 flex gap-7 overflow-x-auto bg-[#fff] px-5 md:px-8" role="group" :aria-label="tx('效果分类')">
        <button v-for="c in [{ id: '', title: '全部' }, ...catalog.categories]" :key="c.id" type="button" :aria-pressed="category === c.id" class="tab" @click="category = c.id">{{ c.id ? txServer(c.title) : tx("全部") }}</button>
        <button v-if="stories" type="button" class="tab" :aria-pressed="category==='story'" @click="category='story'">{{ tx("照片故事") }}</button>
      </div>
      <div class="wall px-1.5" data-testid="effect-wall">
        <button v-if="stories && (!category || category==='story')" class="tile" data-testid="snap-trip" @click="visit()">
          <img src="@/assets/snap-trip.svg" class="picture absolute inset-0 h-full w-full object-cover" alt=""/>
          <span class="absolute left-3 top-3 film bg-ink px-2 py-1 text-xs text-gold-200">{{ tx("照片故事 · 30 秒") }}</span>
          <span class="caption"><span class="name">{{ tx("响指旅行") }}</span><span class="hint">{{ tx("一张自拍，演完五场英式喜剧") }} →</span></span>
        </button>
        <button v-for="t in shown" :key="t.id" type="button" :class="['tile', !category && LARGE.has(t.id) ? 'large' : '']" :data-testid="`effect-${t.id}`" @click="show(t.id)">
          <LoopClip v-bind="effectMedia(t.id)" class="picture" />
          <span class="caption">
            <span class="name">{{ txServer(t.title) }}</span>
            <span class="hint">{{ txServer(t.hint) }}</span>
          </span>
          <span v-if="t.two_images" class="absolute left-3 top-3 film bg-ink px-2 py-1 text-xs text-white">{{ tx("两张图") }}</span>
        </button>
      </div>
    </template>

    <EffectMaker v-if="open && catalog" :key="`${open.id}-${again?.id ?? ''}`" :template="open" :catalog="catalog" :again="again" @close="close" @made="made" />
  </div>
</template>

<style scoped>
.row, .tabs { scrollbar-width: thin; scrollbar-color: theme("colors.slate.700") transparent; }
.tabs { scrollbar-width: none; }
.tab { flex-shrink: 0; border-bottom: 2px solid transparent; padding: 16px 0 14px; font-size: 16px; color: theme("colors.slate.400"); transition: color 0.2s; }
.tab:hover { color: theme("colors.white"); }
.tab[aria-pressed="true"] { border-color: theme("colors.white"); color: theme("colors.white"); }
.wall { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); grid-auto-flow: dense; gap: 6px; }
.tile { position: relative; aspect-ratio: 3 / 4; overflow: hidden; background: theme("colors.neutral.900"); text-align: left; animation: rise 0.7s cubic-bezier(0.22, 1, 0.36, 1) backwards; }
.large { grid-area: span 2 / span 2; }
.picture { transition: transform 1.1s cubic-bezier(0.22, 1, 0.36, 1); }
.caption { position: absolute; inset: auto 0 0; padding: 60px 14px 13px; background: linear-gradient(to top, rgba(5, 8, 15, 0.88), transparent); color: #fff; }
.name { display: block; font-family: theme("fontFamily.serif"); font-weight: 500; font-size: 19px; line-height: 1.25; }
.large .name { font-size: clamp(26px, 3.4vw, 52px); }
.hint { display: block; margin-top: 4px; font-size: 13px; line-height: 1.5; color: theme("colors.slate.200"); }
.tile::after { content: ""; position: absolute; inset: 0; border: 2px solid theme("colors.gold.300"); opacity: 0; transition: opacity 0.2s; }
.tile:focus-visible { outline: none; }
.tile:focus-visible::after { opacity: 1; }
@media (hover: hover) {
  .hint { opacity: 0; transform: translateY(8px); transition: opacity 0.3s, transform 0.3s; }
  .tile:not(.large) .name { transform: translateY(24px); transition: transform 0.35s cubic-bezier(0.22, 1, 0.36, 1); }
  .tile:is(:hover, :focus-visible) :is(.hint, .name) { opacity: 1; transform: none; }
  .tile:hover .picture { transform: scale(1.05); }
  .tile:hover::after { opacity: 1; }
}
@media (min-width: 640px) { .wall { grid-template-columns: repeat(3, minmax(0, 1fr)); } }
@media (min-width: 1024px) { .wall { grid-template-columns: repeat(4, minmax(0, 1fr)); } }
@media (min-width: 1360px) { .wall { grid-template-columns: repeat(6, minmax(0, 1fr)); } }
@keyframes rise { from { opacity: 0; transform: translateY(40px); } }
@media (prefers-reduced-motion: reduce) { .tile { animation: none; } .picture { transition: none; } }
</style>
