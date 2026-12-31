<script setup lang="ts">
import { tx } from "@/i18n";
import { computed, onMounted, reactive, ref } from "vue";
import { RouterLink } from "vue-router";
import "@/components/ecom/guided.css";
import { extractApiError } from "@/api/webApi";
import { fetchDesktopSettings, isReady, saveDesktopKeys, type DesktopSettings, type KeyName } from "@/desktop/mode";

const services: { name: KeyName; label: string; use: string; url: string }[] = [
  { name: "deepseek", label: "DeepSeek API Key", use: tx("写台词"), url: "https://platform.deepseek.com/api_keys" },
  { name: "glm", label: tx("智谱 GLM API Key"), use: tx("看懂商品图、检查成片"), url: "https://open.bigmodel.cn/usercenter/apikeys" },
  { name: "kling", label: tx("可灵 API Key"), use: tx("拍视频、生成场景图，花费主要在这里"), url: "https://klingai.com" },
  { name: "voice", label: tx("火山引擎语音 API Key"), use: tx("配音"), url: "https://console.volcengine.com/speech" },
];

const settings = ref<DesktopSettings | null>(null);
const typed = reactive<Record<KeyName, string>>({ deepseek: "", glm: "", kling: "", voice: "" });
const busy = ref(false);
const saved = ref(false);
const error = ref("");
const changes = computed(() => Object.fromEntries(
  Object.entries(typed).map(([k, v]) => [k, v.trim()]).filter(([, v]) => v)) as Partial<Record<KeyName, string>>);
const ready = computed(() => !!settings.value && isReady(settings.value));

onMounted(async () => {
  try {
    settings.value = await fetchDesktopSettings();
  } catch (err) {
    error.value = extractApiError(err, tx("设置没有加载出来，请关掉窗口重新打开"));
  }
});

async function save(keys: Partial<Record<KeyName, string>>): Promise<void> {
  if (!settings.value || busy.value || !Object.keys(keys).length) return;
  busy.value = true;
  saved.value = false;
  error.value = "";
  try {
    settings.value.keys = await saveDesktopKeys(keys);
    for (const name of Object.keys(keys) as KeyName[]) typed[name] = "";
    saved.value = true;
  } catch (err) {
    error.value = extractApiError(err, tx("密钥没有存成功，请再试一次"));
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <div class="gv max-w-3xl mx-auto space-y-8">
    <div class="space-y-3">
      <h1>{{ ready ? tx("设置") : tx("先填好四个密钥，就能开始拍") }}</h1>
      <p class="gv-soft">{{ tx("密钥就是你在各家服务的付费凭证，钱直接付给它们。密钥加密存在这台电脑上，只在调用对应服务时使用。") }}</p>
    </div>

    <p v-if="error" role="alert" class="rounded-[10px] bg-rose-50 border border-rose-200 px-4 py-3 text-rose-700">{{ error }}</p>

    <form v-if="settings" class="space-y-6" autocomplete="off" @submit.prevent="save(changes)">
      <div v-for="s in services" :key="s.name" class="border-t border-neutral-300 pt-5 space-y-2" :data-testid="`key-${s.name}`">
        <div class="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
          <label :for="`key-${s.name}`" class="font-semibold">{{ s.label }}</label>
          <span class="text-sm" :class="settings.keys[s.name] ? 'font-semibold' : 'gv-soft'">{{ settings.keys[s.name] ? tx("已填好") : tx("还没填") }}</span>
        </div>
        <p class="gv-soft text-sm">{{ s.use }} · <a :href="s.url" target="_blank" rel="noopener" class="underline underline-offset-2">{{ tx("去官网拿密钥") }}</a></p>
        <div class="flex gap-3">
          <input :id="`key-${s.name}`" v-model="typed[s.name]" type="password" autocomplete="new-password" spellcheck="false" maxlength="500"
            class="gv-input min-w-0 flex-1" :placeholder="settings.keys[s.name] ? tx('要换新的再填') : tx('粘贴到这里')" />
          <button v-if="settings.keys[s.name]" type="button" class="min-h-[44px] px-2 underline underline-offset-2" :disabled="busy" @click="save({ [s.name]: '' })">{{ tx("删除") }}</button>
        </div>
      </div>
      <div class="flex flex-wrap items-center gap-4">
        <button type="submit" data-testid="save-keys" :disabled="busy || !Object.keys(changes).length"
          class="min-h-[48px] rounded-[10px] bg-neutral-900 px-6 font-semibold text-white disabled:opacity-40">{{ busy ? tx("正在保存") : tx("保存密钥") }}</button>
        <span v-if="saved" role="status">{{ tx("已保存。") }}</span>
        <RouterLink v-if="ready" to="/ecom/new" class="font-semibold underline underline-offset-4">{{ tx("去做一条视频") }}</RouterLink>
      </div>
    </form>

    <p v-if="settings" class="gv-soft text-sm border-t border-neutral-300 pt-5">{{ tx("成片和所有记录都在这个文件夹：{0}", [settings.data_dir]) }}</p>
  </div>
</template>
