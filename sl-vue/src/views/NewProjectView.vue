<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { useWebProjectStore } from "@/stores/webProjectStore";
import type { ModeOption } from "@/types/web";

const router = useRouter();
const store = useWebProjectStore();

const theme = ref("");
const mode = ref<ModeOption["value"]>("vertical");
const styleName = ref("");
const character = ref("");
const skill = ref("");
const videoProvider = ref("");

const EXAMPLE_THEMES = [
  "为什么很多人越自律越焦虑",
  "30 秒看懂普通人如何用 AI 提升效率",
  "深夜加班后，这 3 个习惯正在悄悄毁掉精力",
];

const selectedStyle = computed(
  () => store.options?.styles.find((st) => st.value === styleName.value) ?? null,
);
const selectedCharacter = computed(
  () => store.options?.characters.find((c) => c.value === character.value) ?? null,
);
const selectedSkill = computed(
  () => store.options?.skills.find((sk) => sk.value === skill.value) ?? null,
);
const providers = computed(() => store.options?.video_providers ?? []);
const defaultProviderName = computed(() => store.options?.default_video_provider ?? "kling");
const selectedProvider = computed(() => {
  const name = videoProvider.value || defaultProviderName.value;
  return providers.value.find((p) => p.name === name) ?? null;
});
const AUDIO_LABEL: Record<string, string> = { none: "无原生音频", optional: "可选原生音频", always: "自带原生音频" };

function durationText(p: { min_duration: number; max_duration: number; durations: number[] }): string {
  if (p.durations.length <= 3) return p.durations.map((d) => `${d}s`).join(" / ");
  return `${p.min_duration}–${p.max_duration}s`;
}

onMounted(async () => {
  store.clearFeedback();
  await store.loadOptions();
});

async function handleSubmit(): Promise<void> {
  const cleaned = theme.value.trim();
  if (!cleaned) return;
  const created = await store.createNewProject({
    theme: cleaned,
    mode: mode.value,
    style_name: styleName.value || null,
    character: character.value || null,
    skill: skill.value || null,
    video_provider: videoProvider.value || null,
  });
  if (created) {
    await router.push({ name: "workbench", params: { id: created.id } });
  }
}
</script>

<template>
  <div class="max-w-3xl mx-auto space-y-6">
    <div class="flex items-center justify-between">
      <div>
        <h1 class="text-2xl font-bold text-slate-100">新建视频项目</h1>
        <p class="text-sm text-slate-400 mt-1">
          填写选题与创作偏好，系统将自动生成多个脚本方案供你挑选。
        </p>
      </div>
      <button
        type="button"
        class="px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 text-xs border border-slate-700"
        @click="router.push({ name: 'projects' })"
      >
        返回列表
      </button>
    </div>

    <div
      v-if="store.error"
      class="rounded-xl bg-amber-500/10 border border-amber-500/40 px-4 py-3 text-sm text-amber-200"
    >
      {{ store.error }}
    </div>

    <form
      class="bg-slate-900/90 border border-slate-800 rounded-2xl p-6 space-y-6"
      @submit.prevent="handleSubmit"
    >
      <!-- Theme -->
      <div class="space-y-2">
        <label class="block text-sm font-medium text-slate-200">选题 / 主题 *</label>
        <textarea
          v-model="theme"
          rows="3"
          required
          maxlength="2000"
          placeholder="例：为什么越自律的人越容易陷入内耗？或粘贴参考文案内容..."
          class="w-full rounded-xl bg-slate-950/90 border border-slate-700 focus:border-indigo-500 px-4 py-3 text-sm text-slate-100 placeholder-slate-500 focus:outline-none"
        />
        <div class="flex flex-wrap items-center gap-1.5 text-xs">
          <span class="text-slate-500">示例：</span>
          <button
            v-for="sample in EXAMPLE_THEMES"
            :key="sample"
            type="button"
            class="px-2.5 py-1 rounded-full bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700/80 transition-colors"
            @click="theme = sample"
          >
            {{ sample }}
          </button>
        </div>
      </div>

      <!-- Mode -->
      <div class="space-y-2">
        <label class="block text-sm font-medium text-slate-200">写稿模式</label>
        <div class="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
          <label
            v-for="m in store.options?.modes || []"
            :key="m.value"
            :class="[
              'flex items-center gap-2.5 px-3.5 py-2.5 rounded-xl border text-sm cursor-pointer transition-colors',
              mode === m.value
                ? 'bg-indigo-600/20 border-indigo-500 text-indigo-100'
                : 'bg-slate-950/70 border-slate-800 text-slate-300 hover:border-slate-700',
            ]"
          >
            <input v-model="mode" type="radio" :value="m.value" class="accent-indigo-500" />
            <span>{{ m.label }}</span>
          </label>
        </div>
      </div>

      <!-- Style / Character / Skill -->
      <div class="grid grid-cols-1 md:grid-cols-3 gap-4">
        <div class="space-y-1.5">
          <label for="select-style" class="block text-xs font-medium text-slate-300">视频风格</label>
          <select
            id="select-style"
            v-model="styleName"
            data-testid="style-select"
            class="w-full rounded-lg bg-slate-950 border border-slate-700 px-3 py-2 text-sm text-slate-100 focus:outline-none focus:border-indigo-500"
          >
            <option value="">默认风格</option>
            <option
              v-for="st in store.options?.styles || []"
              :key="st.value"
              :value="st.value"
              :title="st.description"
            >
              {{ st.label }}
            </option>
          </select>
          <p v-if="selectedStyle?.description" class="text-[11px] text-slate-400 leading-relaxed">
            {{ selectedStyle.description }}
          </p>
        </div>

        <div class="space-y-1.5">
          <label for="select-character" class="block text-xs font-medium text-slate-300">固定主角（可选）</label>
          <select
            id="select-character"
            v-model="character"
            data-testid="character-select"
            class="w-full rounded-lg bg-slate-950 border border-slate-700 px-3 py-2 text-sm text-slate-100 focus:outline-none focus:border-indigo-500"
          >
            <option value="">不指定角色</option>
            <option
              v-for="c in store.options?.characters || []"
              :key="c.value"
              :value="c.value"
              :title="c.description"
            >
              {{ c.label }}
            </option>
          </select>
          <p v-if="selectedCharacter?.description" class="text-[11px] text-slate-400 leading-relaxed">
            {{ selectedCharacter.description }}
          </p>
        </div>

        <div class="space-y-1.5">
          <label for="select-skill" class="block text-xs font-medium text-slate-300">创作技能包（可选）</label>
          <select
            id="select-skill"
            v-model="skill"
            data-testid="skill-select"
            class="w-full rounded-lg bg-slate-950 border border-slate-700 px-3 py-2 text-sm text-slate-100 focus:outline-none focus:border-indigo-500"
          >
            <option value="">默认通用</option>
            <option
              v-for="sk in store.options?.skills || []"
              :key="sk.value"
              :value="sk.value"
              :title="sk.description"
            >
              {{ sk.label }}
            </option>
          </select>
          <p v-if="selectedSkill?.description" class="text-[11px] text-slate-400 leading-relaxed">
            {{ selectedSkill.description }}
          </p>
        </div>
      </div>

      <!-- Video model (Round 2) -->
      <div v-if="providers.length" class="space-y-1.5">
        <label for="select-provider" class="block text-xs font-medium text-slate-300">视频模型</label>
        <select
          id="select-provider"
          v-model="videoProvider"
          data-testid="provider-select"
          class="w-full rounded-lg bg-slate-950 border border-slate-700 px-3 py-2 text-sm text-slate-100 focus:outline-none focus:border-indigo-500"
        >
          <option value="">默认（{{ providers.find((p) => p.name === defaultProviderName)?.label || defaultProviderName }}）</option>
          <option v-for="p in providers" :key="p.name" :value="p.name">
            {{ p.label }} · 约 ¥{{ p.cost_cny_per_sec.toFixed(2) }}/秒{{ p.available ? "" : "（未配置密钥）" }}
          </option>
        </select>
        <div
          v-if="selectedProvider"
          data-testid="provider-caps"
          class="flex flex-wrap gap-1.5 text-[11px] pt-1"
        >
          <span class="px-2 py-0.5 rounded-full bg-slate-800 text-slate-300">时长 {{ durationText(selectedProvider) }}</span>
          <span class="px-2 py-0.5 rounded-full bg-slate-800 text-slate-300">
            {{ selectedProvider.max_ref_images > 0 ? `角色参考图 ≤ ${selectedProvider.max_ref_images} 张` : "单张首帧" }}
          </span>
          <span class="px-2 py-0.5 rounded-full bg-slate-800 text-slate-300">{{ AUDIO_LABEL[selectedProvider.native_audio] }}</span>
          <span
            :class="[
              'px-2 py-0.5 rounded-full',
              selectedProvider.price_verified ? 'bg-emerald-500/15 text-emerald-300' : 'bg-amber-500/15 text-amber-300',
            ]"
          >
            {{ selectedProvider.price_verified ? "单价已按官方核实" : "单价为估算" }}
          </span>
          <span v-if="!selectedProvider.verified" class="px-2 py-0.5 rounded-full bg-amber-500/15 text-amber-300">接口未核实</span>
          <span v-if="!selectedProvider.available" class="px-2 py-0.5 rounded-full bg-rose-500/15 text-rose-300">未配置密钥，生成会失败或回退</span>
        </div>
        <p v-if="selectedProvider?.notes" class="text-[11px] text-slate-500 leading-relaxed">{{ selectedProvider.notes }}</p>
      </div>

      <div class="flex items-center justify-end gap-3 pt-2 border-t border-slate-800">
        <button
          type="button"
          class="px-4 py-2 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 text-sm"
          @click="router.push({ name: 'projects' })"
        >
          取消
        </button>
        <button
          type="submit"
          :disabled="store.submitting || !theme.trim()"
          class="px-6 py-2.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 disabled:bg-slate-700 disabled:text-slate-400 text-white text-sm font-medium transition-colors shadow-lg shadow-indigo-950/50"
        >
          {{ store.submitting ? "正在提交..." : "开始写稿" }}
        </button>
      </div>
    </form>
  </div>
</template>
