<script setup lang="ts">
import { ref } from "vue";
import { tx } from "@/i18n";
import { randomKey, reviewDate } from "./notes";
import type { Packet } from "@/api/delivery";
import PackageCard from "./PackageCard.vue";
const props = defineProps<{ packet: Packet; covers: Record<string, string>; base: string; ready: boolean }>();
const emit = defineEmits<{ approved: [p: Packet]; busy: [v: boolean] }>();
const code = ref("");
const busy = ref(false);
const error = ref("");
const file = ref("package.zip");
const request_id = randomKey();
async function submit() {
  if (busy.value) return;
  const download = !!props.packet.approved_at;
  if (download ? !props.packet.allowed : !props.ready) return;
  busy.value = true;
  emit("busy", true);
  error.value = "";
  try {
    const res = await fetch(props.base + (download ? "/download" : "/approve"), {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Review": "1" },
      body: JSON.stringify({
        digest: props.packet.digest,
        code: code.value.trim(),
        ...(download ? { file: file.value } : { request_id }),
      }),
    });
    if (!res.ok) throw Error();
    if (download) {
      const blob = await res.blob();
      const a = document.createElement("a");
      a.download = file.value;
      a.href = URL.createObjectURL(blob);
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 60000);
    } else {
      const data = await res.json();
      if (data.request_id !== request_id || data.package?.digest !== props.packet.digest) throw Error();
      code.value = "";
      emit("approved", data.package);
    }
  } catch {
    error.value = tx("请核对独立验证码，或刷新查看当前授权和回执。");
  } finally {
    busy.value = false;
    emit("busy", false);
  }
}
</script>
<template>
  <PackageCard :packet="packet" :covers="covers" />
  <section class="decision">
    <template v-if="packet.approved_at">
      <strong
        >{{ packet.offline ? tx("线下终审已登记") : tx("已通过终审") }} · V{{ packet.manifest.version }}</strong
      >
      <p>{{ reviewDate(packet.approved_at) }}</p>
      <p v-if="!packet.allowed">{{ tx("尚未开放下载。如已获准，请刷新。") }}</p>
      <template v-else>
        <select v-model="file" :aria-label="tx('文件清单')" :disabled="busy">
          <option
            v-for="name in ['package.zip', 'manifest.json', ...Object.keys(packet.manifest.files)]"
            :key="name"
          >
            {{ name }}
          </option>
        </select>
        <label>{{ tx("领取码") }}<input type="password" autocomplete="off" v-model="code" /></label>
        <button class="primary" :disabled="busy || !code" data-testid="pickup" @click="submit">
          {{ tx("下载所选文件") }}
        </button>
      </template>
    </template>
    <template v-else-if="ready">
      <p>{{ tx("请核对成片、两张封面和文案。终审通过后本轮停止收集意见，发布另行决定。") }}</p>
      <label
        >{{ tx("终审码") }}<input type="password" autocomplete="off" data-testid="approval-code" v-model="code"
      /></label>
      <button class="primary" :disabled="busy || !code" data-testid="approve-package" @click="submit">
        {{ tx("通过 V{0} 交付包终审", [packet.manifest.version]) }}
      </button>
    </template>
    <p role="alert" v-if="error">{{ error }}</p>
  </section>
</template>
