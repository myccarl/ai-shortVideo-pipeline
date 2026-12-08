<script setup lang="ts">
import { nextTick, ref, watch } from "vue";
import { buildAuthorizedAssetUrl } from "@/api/webApi";
import type { SseConnectionState } from "@/composables/useProjectEvents";
import type { WebProjectEvent } from "@/types/web";

const props = defineProps<{
  events: WebProjectEvent[];
  connectionState: SseConnectionState;
}>();

const scrollContainer = ref<HTMLElement | null>(null);

watch(
  () => props.events.length,
  async () => {
    await nextTick();
    if (scrollContainer.value) {
      scrollContainer.value.scrollTop = scrollContainer.value.scrollHeight;
    }
  },
);

function formatTime(iso: string): string {
  if (!iso) return "";
  try {
    const d = new Date(iso.endsWith("Z") ? iso : `${iso}Z`);
    return d.toLocaleTimeString("zh-CN", { hour12: false });
  } catch {
    return iso.slice(11, 19);
  }
}

function asString(v: unknown): string {
  return typeof v === "string" ? v : v == null ? "" : String(v);
}

const connectionDotClass: Record<SseConnectionState, string> = {
  idle: "bg-slate-500",
  connecting: "bg-amber-400 animate-pulse",
  open: "bg-emerald-400",
  reconnecting: "bg-amber-400 animate-pulse",
  closed: "bg-slate-500",
};

const connectionLabel: Record<SseConnectionState, string> = {
  idle: "未连接",
  connecting: "连接中",
  open: "实时已连",
  reconnecting: "重连补发中",
  closed: "已断开",
};
</script>

<template>
  <aside class="flex flex-col h-full bg-slate-900/90 border border-slate-800 rounded-xl overflow-hidden">
    <div class="px-4 py-3 border-b border-slate-800 flex items-center justify-between shrink-0">
      <div>
        <h3 class="text-sm font-semibold text-slate-100">实时消息流</h3>
        <p class="text-[11px] text-slate-400">管线进度与生成回执</p>
      </div>
      <div class="flex items-center gap-1.5 text-xs text-slate-300">
        <span :class="['w-2 h-2 rounded-full', connectionDotClass[connectionState]]" />
        <span>{{ connectionLabel[connectionState] }}</span>
      </div>
    </div>

    <div ref="scrollContainer" class="flex-1 overflow-y-auto p-3 space-y-2.5 text-xs">
      <div v-if="events.length === 0" class="text-center text-slate-500 py-8">
        暂无消息，等待任务推送...
      </div>

      <template v-for="ev in events" :key="ev.id">
        <!-- Message bubble -->
        <div
          v-if="ev.type === 'message' || ev.type === 'text'"
          class="bg-slate-800/80 border border-slate-700/60 rounded-lg p-3 space-y-1"
        >
          <div class="flex items-center justify-between text-[10px] text-slate-400">
            <span>系统消息</span>
            <span>{{ formatTime(ev.created_at) }}</span>
          </div>
          <div class="text-slate-200 whitespace-pre-wrap break-words leading-relaxed">
            {{ asString(ev.payload.text) }}
          </div>
        </div>

        <!-- File / Asset card -->
        <div
          v-else-if="ev.type === 'file'"
          class="bg-indigo-950/40 border border-indigo-500/30 rounded-lg p-3 space-y-2"
        >
          <div class="flex items-center justify-between text-[10px] text-indigo-300">
            <span>生成文件 · {{ asString(ev.payload.title) || "附件" }}</span>
            <span>{{ formatTime(ev.created_at) }}</span>
          </div>
          <img
            v-if="ev.payload.kind === 'image' && asString(ev.payload.url)"
            :src="buildAuthorizedAssetUrl(asString(ev.payload.url))"
            :alt="asString(ev.payload.title)"
            class="w-full max-h-40 object-cover rounded border border-slate-700"
          />
          <video
            v-else-if="ev.payload.kind === 'video' && asString(ev.payload.url)"
            :src="buildAuthorizedAssetUrl(asString(ev.payload.url))"
            controls
            preload="metadata"
            class="w-full max-h-48 rounded bg-black border border-slate-700"
          />
          <div v-if="asString(ev.payload.caption)" class="text-slate-300">
            {{ asString(ev.payload.caption) }}
          </div>
          <a
            v-if="asString(ev.payload.url)"
            :href="buildAuthorizedAssetUrl(`${asString(ev.payload.url)}?download=1`)"
            class="inline-flex items-center text-[11px] text-indigo-300 hover:text-indigo-200 underline"
          >
            下载 {{ asString(ev.payload.title) || "文件" }}
          </a>
        </div>

        <!-- Progress milestone -->
        <div
          v-else-if="ev.type === 'progress'"
          class="px-3 py-2 rounded-lg bg-slate-800/40 border border-slate-800 flex items-center justify-between gap-2 text-slate-300"
        >
          <span class="truncate">{{ asString(ev.payload.message) || asString(ev.payload.stage) }}</span>
          <span class="shrink-0 font-mono text-[11px] text-sky-400">
            {{ ev.payload.progress != null ? `${ev.payload.progress}%` : "" }}
          </span>
        </div>

        <!-- Status change pill -->
        <div
          v-else-if="ev.type === 'status'"
          class="text-center py-1"
        >
          <span class="inline-block px-2.5 py-0.5 rounded-full bg-slate-800 text-slate-400 text-[11px] border border-slate-700/60">
            状态更新：{{ asString(ev.payload.message) || asString(ev.payload.status) }}
          </span>
        </div>
      </template>
    </div>
  </aside>
</template>
