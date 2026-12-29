<script setup lang="ts">
import FilePicker from "@/components/FilePicker.vue";
import { ref } from "vue";
import { encodeMedia, type Changes } from "@/api/commercial";
import { tx } from "@/i18n";

const props = defineProps<{ kind: "voice" | "effect"; disabled: boolean }>();
const emit = defineEmits<{ recording: [value: Changes["recordings"][string], digest: string] }>();
const consent = ref(false);
const loading = ref(false);
const error = ref("");
async function choose(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = "";
  if (!file || !consent.value || loading.value) return;
  loading.value = true;
  error.value = "";
  try {
    if (file.size > 8 * 1024 * 1024) throw Error();
    const bytes = new Uint8Array(await file.arrayBuffer());
    if (String.fromCharCode(...bytes.slice(0, 4)) !== "RIFF" || String.fromCharCode(...bytes.slice(8, 12)) !== "WAVE") throw Error();
    const { data, digest } = await encodeMedia(bytes);
    if (consent.value && !props.disabled) emit("recording", { wav: data, authorized: true }, digest);
    consent.value = false;
  } catch { error.value = tx("请选择不超过 8 MiB 的 WAV 录音。"); }
  finally { loading.value = false; }
}
</script>

<template>
  <div class="space-y-2">
    <label class="flex gap-1"><input type="checkbox" v-model="consent" :data-testid="kind+'-consent'" />{{ tx("我确认该录音在本工单内部制作许可范围内") }}</label>
    <FilePicker class="max-w-full" accept=".wav,audio/wav" :data-testid="kind+'-file'" :disabled="!consent || loading" @change="choose" />
    <p v-if="error" role="alert">{{ error }}</p>
  </div>
</template>
