<script setup lang="ts">
import { ref, watch } from "vue";
import { tx } from "@/i18n";
import { readBriefMedia, type Media } from "@/api/brief";
import { mediaName, seconds } from "./brief";

const props = defineProps<{ orderId: string; item: Media }>();
const url = ref("");
const error = ref(false);
const playback = ref(false);

// A bearer request keeps session material out of video/image URLs. Clips are
// fetched only on demand. Never retain a blob after a scope or source change.
watch([() => props.item, playback], async ([item, play], _, dispose) => {
  const controller = new AbortController();
  let current = "";
  url.value = "";
  error.value = false;
  dispose(() => {
    controller.abort();
    if (current) URL.revokeObjectURL(current);
  });
  if (item.kind === "clip" && !play) return;
  try {
    const blob = await readBriefMedia(props.orderId, item, controller.signal);
    if (!controller.signal.aborted) url.value = current = URL.createObjectURL(blob);
  } catch {
    if (!controller.signal.aborted) error.value = true;
  }
}, { immediate: true });
</script>

<template>
  <figure class="space-y-2">
    <div v-if="item.kind === 'clip' && !playback" class="grid aspect-video items-center justify-center bg-neutral-100">
      <button type="button" class="muted" @click="playback = true">▶ {{ tx("查看原片") }}</button>
    </div>
    <p v-else-if="error" class="caution">{{ tx("预览不可用，请重新核实原件及许可。") }}</p>
    <div v-else-if="!url" class="aspect-video grid place-items-center bg-neutral-100 hint">{{ tx("正在读取…") }}</div>
    <video v-else-if="item.kind === 'clip'" class="aspect-video w-full object-contain bg-ink" controls playsinline
      :src="url" @error="error = true" />
    <img v-else class="aspect-video w-full object-contain bg-ink" :src="url" :alt="mediaName(item)" @error="error = true" />
    <figcaption class="hint">{{ item.width }} × {{ item.height }} · {{ item.width > item.height ? tx("横版") : item.width === item.height ? tx("方形") : tx("竖版") }}
      <template v-if="item.kind === 'clip'"> · {{ seconds(item.duration_ms) }} · {{ item.has_audio ? tx("有音轨") : tx("无音轨") }}</template>
    </figcaption>
  </figure>
</template>
