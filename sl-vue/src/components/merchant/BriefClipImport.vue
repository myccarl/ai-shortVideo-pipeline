<script setup lang="ts">
import FilePicker from "@/components/FilePicker.vue";
import { computed, ref } from "vue";
import type { Grant } from "@/api/merchant";
import type { Media } from "@/api/brief";
import { tx } from "@/i18n";

const props = defineProps<{ grants: Grant[]; media: Media[] }>();
const emit = defineEmits<{ upload: [grantId: string, file: File] }>();
const available = computed(() => props.grants.filter(g => g.kind === "manual" && !props.media.some(m => m.grant_id === g.id)));
const grant = ref("");
const clip = ref<File>();
const invalid = ref(false);
function select(e: Event) {
  const file = (e.target as HTMLInputElement).files?.[0];
  invalid.value = !!file && (!/\.(mp4|mov)$/i.test(file.name) || !file.size || file.size > 100 * 1024 * 1024);
  clip.value = invalid.value ? undefined : file;
}
</script>

<template>
  <details class="border border-neutral-200 p-4">
    <summary class="text-gold-700">{{ tx("导入已授权的实拍片段") }}</summary>
    <p class="hint">{{ tx("先在工单手工登记内部制作许可。每个编号只绑定一段实拍，换片需新登记。文件单独保存在工作台，不会发给模型。") }}</p>
    <p v-if="!available.length" class="caution">{{ tx("暂无可绑定的手工许可。请先返回工单登记。") }}</p>
    <template v-else>
      <div class="fields mt-4">
        <label>{{ tx("实拍许可") }}
          <select name="clip-grant" v-model="grant">
            <option value="">{{ tx("选择台账编号") }}</option>
            <option v-for="g in available" :key="g.id" :value="g.id">{{ g.source_id }} · {{ g.evidence_ref }}</option>
          </select>
        </label>
        <label>{{ tx("实拍文件") }}
          <FilePicker name="clip-file" accept="video/mp4,video/quicktime,.mp4,.mov" @change="select" />
        </label>
      </div>
      <p class="hint" :class="{ 'text-rose-700': invalid }">{{ tx("仅 MP4 / MOV，H.264，音轨可选 AAC。最多 100 MiB、10 分钟、4K。") }}</p>
      <button class="muted mt-3" type="button" :disabled="!clip || !available.some(g => g.id === grant)"
        @click="clip && emit('upload', grant, clip)">{{ tx("核验并导入实拍") }}</button>
    </template>
  </details>
</template>
