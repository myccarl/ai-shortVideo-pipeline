<script setup lang="ts">
import { computed } from "vue";
import { tx } from "@/i18n";
import { channelName } from "./notes";
import type { Packet } from "@/api/delivery";
const props = defineProps<{ packet: Packet; covers: Record<string, string> }>();
const m = computed(() => props.packet.manifest);
const post = computed(() => m.value.content);
</script>

<template>
  <article class="packet">
    <strong>{{ tx("交付包") }} · V{{ m.version }} · {{ m.product }}</strong>
    <p>{{ channelName(m.channel) }} · {{ m.price ? "¥" + m.price : tx("无标价") }}</p>
    <p v-if="m.price">{{ m.unit }} · {{ m.conditions }}</p>
    <p v-if="m.start || m.end">{{ m.start }} – {{ m.end }} · {{ m.timezone }}</p>
    <div class="covers">
      <img :src="covers['portrait.jpg']" alt="3:4" />
      <img :src="covers['landscape.jpg']" alt="4:3" />
    </div>
    <strong>{{ post.title }}</strong>
    <p>{{ post.caption }}</p>
    <p>{{ post.topics.map((t) => "#" + t.replace(/^#+/, "")).join(" ") }}</p>
    <p>{{ tx("AI 声明") }} · {{ post.disclosure }}</p>
    <p>{{ tx("发布前核对") }} · {{ post.checklist }}</p>
    <p v-if="post.changes">{{ tx("本次变化") }} · {{ post.changes }}</p>
    <details>
      <summary>{{ tx("文件清单") }} · {{ packet.digest.slice(0, 12) }}</summary>
      <small>SHA-256 · {{ packet.digest }}</small>
      <p v-for="(hash, name) in m.files" :key="name">{{ name }} · {{ hash }}</p>
    </details>
  </article>
</template>
<style scoped>
.packet {
  display: grid;
  gap: 9px;
  min-width: 0;
  overflow-wrap: anywhere;
}
.packet .covers {
  display: grid;
  grid-template-columns: 9fr 16fr;
  gap: 6px;
  align-items: center;
}
.packet img {
  width: 100%;
  border-radius: 6px;
}
.packet p {
  white-space: pre-wrap;
  margin: 0;
}
.packet details {
  font-size: 12px;
}
</style>
