<script setup lang="ts">
import { tx, txServer } from "@/i18n";
import { onBeforeUnmount, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { buildAuthorizedAssetUrl, extractApiError } from "@/api/webApi";
import { queueLabel } from "@/types/web";
import { listEcomJobs } from "@/api/ecomApi";
import { DESKTOP_MODE } from "@/desktop/mode";
import { useAuthStore } from "@/stores/auth";
import { ecomStatusClass, isEcomJobActive, type EcomJobSummary } from "@/types/ecom";
import { formatTime } from "@/utils/time";
import EcomTabs from "@/components/ecom/EcomTabs.vue";

const router = useRouter();
const desktopAuth = DESKTOP_MODE ? useAuthStore() : null;
const jobs = ref<EcomJobSummary[]>([]);
const loading = ref(false);
const error = ref("");
let timer: ReturnType<typeof setInterval> | null = null;

async function load(): Promise<void> {
  loading.value = true;
  try {
    const previous = jobs.value;
    jobs.value = await listEcomJobs();
    if (desktopAuth && (!previous.length || jobs.value.some((job) =>
      !isEcomJobActive(job.status) && previous.find((p) => p.job_id === job.job_id)?.status !== job.status
    ))) void desktopAuth.load();
    error.value = "";
  } catch (err) {
    error.value = extractApiError(err, tx("加载带货视频列表失败"));
  } finally {
    loading.value = false;
  }
}

onMounted(async () => {
  await load();
  // Keep progress fresh while something is generating.
  timer = setInterval(() => {
    if (jobs.value.some((j) => isEcomJobActive(j.status))) void load();
  }, 4000);
});

onBeforeUnmount(() => {
  if (timer) clearInterval(timer);
});
</script>

<template>
  <div class="max-w-7xl mx-auto space-y-6">
    <EcomTabs active="/ecom" />
    <div class="flex flex-wrap items-center justify-between gap-4">
      <div>
        <h1 class="font-serif text-[34px] leading-tight text-neutral-900">{{ tx("带货视频") }}</h1>
        <p class="text-sm text-neutral-500 mt-1">
          {{ tx("上传商品图、填写卖点，自动生成带配音、字幕和价格牌的 9:16 带货成片。") }}
        </p>
      </div>
      <div class="flex items-center gap-2.5">
        <button
          type="button"
          :disabled="loading"
          class="px-3.5 py-2 rounded-lg bg-neutral-100 hover:bg-neutral-200 text-neutral-800 text-sm border border-neutral-200"
          @click="load()"
        >
          {{ loading ? tx("刷新中...") : tx("刷新") }}
        </button>
        <button
          type="button"
          data-testid="ecom-new"
          class="px-4 py-2 rounded-lg bg-neutral-900 hover:bg-blue-700 text-white text-sm font-medium"
          @click="router.push({ name: 'ecom-new' })"
        >
          {{ tx("+ 新建带货视频") }}
        </button>
      </div>
    </div>

    <div v-if="error" class="rounded-xl bg-rose-50 border border-rose-200 px-4 py-3 text-sm text-rose-700">
      {{ error }}
    </div>

    <div
      v-if="!loading && jobs.length === 0 && !error"
      class="rounded-2xl bg-white border border-dashed border-neutral-200 p-12 text-center space-y-3"
    >
      <h2 class="font-serif text-lg text-neutral-900">{{ tx("还没有带货视频") }}</h2>
      <p class="text-sm text-neutral-500">{{ tx("一张商品图就能开始；服装用上身图效果最好。") }}</p>
      <button
        type="button"
        class="px-5 py-2.5 rounded-lg bg-neutral-900 hover:bg-blue-700 text-white text-sm font-medium"
        @click="router.push({ name: 'ecom-new' })"
      >
        {{ tx("做第一条带货视频") }}
      </button>
    </div>

    <div v-else class="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-5 gap-4">
      <div
        v-for="job in jobs"
        :key="job.job_id"
        data-testid="ecom-job-card"
        class="group bg-white border border-neutral-200 hover:border-blue-700 rounded-xl overflow-hidden cursor-pointer flex flex-col"
        @click="router.push({ name: 'ecom-job', params: { id: job.job_id } })"
      >
        <div class="relative aspect-[9/16] bg-neutral-100">
          <img
            v-if="job.cover_url"
            :src="buildAuthorizedAssetUrl(job.cover_url)"
            :alt="job.title"
            class="w-full h-full object-cover"
          />
          <div v-else class="w-full h-full flex items-center justify-center px-4 text-center text-sm text-neutral-500">
            {{ job.title }}
          </div>
          <span
            class="absolute top-2 left-2 px-2 py-0.5 rounded border text-[11px] font-medium"
            :class="ecomStatusClass(job.status)"
          >
            {{ queueLabel(job.queue) || txServer(job.status_label) }}<template v-if="job.status === 'running'"> {{ job.percent }}%</template>
          </span>
          <span
            v-if="job.source === 'cli'"
            class="absolute top-2 right-2 px-2 py-0.5 rounded bg-white/90 border border-neutral-200 text-[11px] text-neutral-600"
          >
            {{ tx("命令行") }}
          </span>
        </div>
        <div class="p-3 space-y-1">
          <div class="text-sm font-medium text-neutral-900 line-clamp-2">{{ job.title || job.job_id }}</div>
          <div class="text-xs text-neutral-500 flex justify-between">
            <span>{{ formatTime(job.created_at, { includeDate: true }) }}</span>
            <span v-if="job.cost?.total != null">¥{{ Number(job.cost.total).toFixed(2) }}</span>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
