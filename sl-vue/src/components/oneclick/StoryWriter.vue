<script setup lang="ts">
import { computed, ref } from "vue";
import { onBeforeRouteLeave, onBeforeRouteUpdate } from "vue-router";
import { isAxiosError } from "axios";
import { tx, type Locale } from "@/i18n";
import { getWriter, writeStory, type WriterOptions } from "@/api/oneClick";
import { extractApiError } from "@/api/webApi";
import { fetchMe } from "@/api/accountApi";
import { useAuthStore } from "@/stores/auth";
import { secondsLabel, type Draft, type StoryProject } from "./story";

const props = defineProps<{
  topic: string;
  locale: Locale;
  ratio: Draft["ratio"];
  seconds: number;
  revision?: { project_id: string; base: number; source: number };
  disabled: boolean;
}>();
const emit = defineEmits<{ written: [project: StoryProject] }>();
const auth = useAuthStore();
const options = ref<WriterOptions>();
const dialog = ref<HTMLDialogElement>();
const pending = ref(false);
const error = ref("");
const language = { zh: tx("中文"), en: tx("英语"), ru: tx("俄语") };
const reserve = computed(() => options.value?.reserve_cny.toFixed(2));
const label = computed(() => props.revision ? tx("换个创意") : tx("AI 编剧"));
const unavailable = ref("");
getWriter().then(data => {
  options.value = data;
  if (!data.enabled) unavailable.value = tx("当前工作区未启用 AI 编剧");
}).catch(() => { unavailable.value = tx("AI 编剧暂不可用"); });

onBeforeRouteLeave(to => !pending.value || to.name === "login");
onBeforeRouteUpdate(() => !pending.value);
function warn(event: BeforeUnloadEvent) { event.preventDefault(); }

async function confirm() {
  if (!options.value?.enabled || props.disabled || pending.value || error.value) return;
  pending.value = true;
  window.addEventListener("beforeunload", warn);
  try {
    const request = props.revision ?? {
      topic: props.topic, locale: props.locale, ratio: props.ratio, seconds: props.seconds,
    };
    const result = await writeStory(request, options.value.reserve_cny);
    dialog.value?.close();
    emit("written", result);
  } catch (e) {
    error.value = isAxiosError(e) && !e.response
      ? tx("未收到写稿结果。请先查看「我的作品」和用量，避免重复付费。")
      : extractApiError(e, tx("写稿失败，请查看用量。"));
  } finally {
    pending.value = false;
    window.removeEventListener("beforeunload", warn);
    // Refresh the header even if a paid request produced no usable script.
    if (auth.me) void fetchMe().then(({ me, usage }) => {
      if (auth.me?.workspace.id === me.workspace.id) auth.usage = usage;
    }).catch(() => {});
  }
}
</script>

<template>
  <button type="button" :data-testid="revision ? 'alternative' : 'story-write'"
    :disabled="disabled || !options?.enabled || pending"
    :class="revision ? 'gv-btn w-full' : 'bg-ink px-6 py-3 text-white hover:bg-black'"
    class="flex min-h-14 flex-wrap items-center justify-center gap-x-3 font-semibold disabled:opacity-60"
    @click="error = ''; dialog?.showModal()">
    <span v-if="unavailable" class="text-sm">{{ unavailable }}</span>
    <template v-else>
      <span class="flex items-center gap-2"><i class="h-3 w-3 bg-[var(--s0)]" />{{ label }}</span>
      <span v-if="options" class="text-xs font-medium">{{ tx("预留 ¥{0}", [reserve]) }}</span>
    </template>
  </button>
  <dialog v-if="options?.enabled" ref="dialog" :aria-label="label" data-testid="writer-dialog"
    class="!m-auto max-h-[90dvh] w-[min(92vw,510px)] overflow-auto border border-ink bg-white p-4 text-left text-ink backdrop:bg-black/60 sm:p-7"
    @cancel="pending && $event.preventDefault()">
    <div class="flex flex-wrap items-center gap-2 text-sm">
      <strong class="bg-[var(--s0)] px-2 py-1">{{ tx("AI 编剧") }}</strong>
      {{ options.model === "deepseek-v4-pro" ? "DeepSeek V4 Pro" : options.model }}
    </div>
    <h2 class="!mt-4 text-xl font-semibold sm:text-2xl">{{ revision ? tx("换个创意") : tx("写一篇虚构故事") }}</h2>
    <p class="mt-2 max-h-28 overflow-auto whitespace-pre-wrap break-words text-base sm:text-lg">{{ topic }}</p>
    <p class="mt-2 text-sm text-neutral-600">
      {{ language[locale] }} · {{ seconds ? secondsLabel(seconds) : tx("智能时长") }} · {{ ratio }}
    </p>
    <div class="my-4 space-y-3 border-y py-3 text-sm sm:py-4 sm:leading-6">
      <p>{{ revision
        ? tx("将想法和 V{0} 的剧本发给模型，另写一个虚构故事。原版本会保留。", [revision.source])
        : tx("将上面的想法发给模型，写出故事和分镜描述。") }}
        {{ tx("仅生成文字，不生成画面、配音或视频。") }}</p>
      <div class="flex flex-wrap items-baseline justify-between gap-x-2">
        <strong>{{ tx("本次写稿预留") }}</strong>
        <strong class="text-2xl">¥{{ reserve }}</strong>
      </div>
      <p class="text-neutral-600">{{ tx("按模型返回的用量和高峰单价估算，实际费用以服务商账单为准。") }}</p>
    </div>
    <p v-if="pending" data-testid="writer-pending" role="status" class="font-semibold">
      {{ tx("正在写剧本，请保持页面打开…") }}
    </p>
    <p v-if="error" role="alert" class="mb-4 text-rose-700">{{ error }}</p>
    <div v-if="!pending" class="flex flex-wrap items-center justify-end gap-x-5 gap-y-2">
      <button type="button" data-testid="writer-cancel" class="px-3 py-3" autofocus
        @click="dialog?.close()">{{ error ? tx("关闭") : tx("取消") }}</button>
      <button v-if="!error" type="button" data-testid="writer-confirm" class="bg-ink px-5 py-3 font-semibold text-white hover:bg-black"
        @click="confirm">{{ tx("确认付费写稿") }}</button>
    </div>
  </dialog>
</template>
