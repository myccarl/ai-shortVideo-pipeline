<script setup lang="ts">
import { tx, txServer } from "@/i18n";
import { computed, ref, watch } from "vue";
import client from "@/api/client";
import { extractApiError } from "@/api/webApi";
import { useAuthStore } from "@/stores/auth";

interface Insight {
  evidence_id: string;
  preference: string;
  structure: string;
  why: string;
  simulated: boolean;
}

const props = defineProps<{ styleName: string }>();
const emit = defineEmits<{ prioritize: [topic: string] }>();
const auth = useAuthStore();
const category = ref("");
const platform = ref("douyin");
const account = ref("");
const preview = ref(false);
const busy = ref(false);
const message = ref("");
const suggestion = ref<Insight>();
const prioritize = ref(false);
const useHint = ref(false);
const params = computed(() => ({
  category: category.value, style: props.styleName, platform: platform.value,
  account: account.value, simulated: preview.value,
}));
let revision = 0;
watch([params, () => auth.me?.workspace?.id, () => auth.me?.user_id], () => {
  revision++;
  busy.value = false;
  message.value = "";
  suggestion.value = undefined;
  prioritize.value = useHint.value = false;
}, { flush: "sync" });
watch([prioritize, suggestion], () => {
  const item = suggestion.value;
  emit("prioritize", prioritize.value && item && !item.simulated
    ? category.value + tx("演示：") + item.structure : "");
});

async function lookup(expected?: string) {
  const version = ++revision;
  busy.value = true;
  message.value = "";
  try {
    const { data } = await client.get<Insight[]>("/api/v1/web/experiment-preferences", { params: params.value });
    if (version !== revision) return false;
    suggestion.value = data.find(i => i.simulated === preview.value && (!expected || i.evidence_id === expected));
    if (!suggestion.value) message.value = expected ? tx("建议已失效，请重新确认选题。") : tx("当前范围暂无已批准的建议。");
  } catch (err) {
    if (version !== revision) return false;
    suggestion.value = undefined;
    message.value = extractApiError(err);
  } finally {
    if (version === revision) busy.value = false;
  }
  if (!suggestion.value || !expected) prioritize.value = useHint.value = false;
  return !!suggestion.value;
}

async function apply(theme: string): Promise<string | null> {
  if (!suggestion.value || preview.value || (!useHint.value && !prioritize.value)) return theme;
  if (!await lookup(suggestion.value.evidence_id)) return null;
  if (!useHint.value || suggestion.value.simulated) return theme;
  const result = theme + tx("\n创意提示：") + suggestion.value.preference;
  if (result.length <= 2000) return result;
  message.value = tx("选题和提示合计超过 2000 字，请缩短选题或取消提示。");
  return null;
}
defineExpose({ apply });
</script>

<template>
  <details class="rounded-xl border border-neutral-200 p-4 text-sm">
    <summary class="cursor-pointer font-medium">{{ tx("参考已批准的实验经验（可选）") }}</summary>
    <p class="mt-2 text-neutral-500">{{ tx("按当前风格、品类和发布账号查找，仅使用你批准的建议。") }}</p>
    <div class="my-3 flex flex-wrap items-center gap-2">
      <input v-model.trim="category" maxlength="80" :placeholder="tx('品类')" :aria-label="tx('品类')" />
      <select v-model="platform" :aria-label="tx('发布平台')">
        <option value="douyin">{{ tx("抖音") }}</option><option value="shipinhao">{{ tx("视频号") }}</option>
        <option value="xiaohongshu">{{ tx("小红书") }}</option><option value="kuaishou">{{ tx("快手") }}</option>
        <option value="bilibili">{{ tx("哔哩哔哩") }}</option><option value="other">{{ tx("其他") }}</option>
      </select>
      <input v-model.trim="account" maxlength="80" :placeholder="tx('发布账号')" :aria-label="tx('发布账号')" />
      <label><input v-model="preview" type="checkbox" /> {{ tx("只看模拟") }}</label>
      <button type="button" class="rounded-lg bg-slate-800 px-3 py-2 text-white disabled:opacity-50"
              :disabled="busy || !styleName || !category || !account" @click="lookup()">{{ tx("查看建议") }}</button>
    </div>
    <p v-if="!styleName">{{ tx("请先选择写稿风格。") }}</p>
    <p v-if="message" role="status" class="text-amber-800">{{ message }}</p>
    <section v-if="suggestion" class="space-y-2 rounded-lg bg-teal-50 p-3 text-teal-950">
      <p>{{ txServer(suggestion.preference) }}</p>
      <p class="text-xs">{{ tx("为何推荐：{0} · 证据 {1}", [txServer(suggestion.why), suggestion.evidence_id]) }}</p>
      <p v-if="suggestion.simulated">{{ tx("模拟案例，仅供查看。") }}</p>
      <div v-else class="flex flex-wrap gap-4">
        <label><input v-model="prioritize" type="checkbox" /> {{ tx("相关选题排在示例首位") }}</label>
        <label><input v-model="useHint" type="checkbox" /> {{ tx("本次写稿附上创意提示") }}</label>
      </div>
    </section>
  </details>
</template>

<style scoped>
input:not([type=checkbox]),select { max-width:100%; padding:8px; border:1px solid theme("colors.neutral.300"); border-radius: 2px }
</style>
