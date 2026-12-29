<script setup lang="ts">
import { tx, txServer } from "@/i18n";
import { computed, onMounted, ref } from "vue";
import { RouterLink, useRouter } from "vue-router";
import CharacterCast from "@/components/home/CharacterCast.vue";
import ProductPicker from "@/components/ProductPicker.vue";
import ExperimentPreferences from "@/components/ExperimentPreferences.vue";
import { useWebProjectStore } from "@/stores/webProjectStore";
import type { ModeOption } from "@/types/web";

const router = useRouter();
const store = useWebProjectStore();

const { theme: startTheme, character: startCharacter } = router.currentRoute?.value.query ?? {};
const theme = ref(typeof startTheme === "string" ? startTheme : "");
const preferences = ref<InstanceType<typeof ExperimentPreferences>>();
const preferredTopic = ref("");
const checking = ref(false);
const productIds = ref<string[]>([]);
const mode = ref<ModeOption["value"]>("vertical");
const styleName = ref("");
const character = ref(typeof startCharacter === "string" ? startCharacter : "");
const skill = ref("");
const videoProvider = ref("");

const EXAMPLE_THEMES = [
  tx("为什么很多人越自律越焦虑"),
  tx("30 秒看懂普通人如何用 AI 提升效率"),
  tx("深夜加班后，这 3 个习惯正在悄悄毁掉精力"),
];

const selectedStyle = computed(
  () => store.options?.styles.find((st) => st.value === styleName.value) ?? null,
);
const selectedCharacter = computed(
  () => store.options?.characters.find((c) => c.value === character.value) ?? null,
);
const myCharacters = computed(() => (store.options?.characters || []).filter((c) => c.builtin === false));
const exampleCharacters = computed(
  () => (store.options?.characters || []).filter((c) => c.builtin !== false),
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
const AUDIO_LABEL: Record<string, string> = { none: tx("无原生音频"), optional: tx("可选原生音频"), always: tx("自带原生音频") };

function durationText(p: { min_duration: number; max_duration: number; durations: number[] }): string {
  if (p.durations.length <= 3) return p.durations.map((d) => tx("{0}s", [d])).join(" / ");
  return tx("{0}s", [`${p.min_duration}–${p.max_duration}`]);
}

onMounted(async () => {
  store.clearFeedback();
  // force: characters created on the character page since the last visit must show up
  await store.loadOptions(true);
  // 从首页带来的主角可能已被删除
  if (character.value && store.options && !selectedCharacter.value) character.value = "";
});

async function handleSubmit(): Promise<void> {
  const cleaned = theme.value.trim();
  if (!cleaned || checking.value || store.submitting) return;
  checking.value = true;
  const topic = preferences.value ? await preferences.value.apply(cleaned) : cleaned;
  checking.value = false;
  if (!topic || theme.value.trim() !== cleaned) return;
  const created = await store.createNewProject({
    theme: topic,
    ...(productIds.value.length ? { product_ids: productIds.value } : {}),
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
        <h1 class="font-serif text-[34px] leading-tight text-neutral-900">{{ tx("新建视频项目") }}</h1>
        <p class="text-sm text-neutral-500 mt-1">
          {{ tx("填写选题与创作偏好，系统将自动生成多个脚本方案供你挑选。") }}
        </p>
      </div>
      <button
        type="button"
        class="px-3 py-1.5 rounded-lg bg-neutral-100 hover:bg-neutral-200 text-neutral-700 text-xs border border-neutral-200"
        @click="router.push({ name: 'projects' })"
      >
        {{ tx("返回列表") }}
      </button>
    </div>

    <div
      v-if="store.error"
      class="rounded-xl bg-amber-50 border border-amber-200 px-4 py-3 text-sm text-amber-700"
    >
      {{ txServer(store.error) }}
    </div>

    <form
      class="bg-white border border-neutral-200 rounded-2xl p-6 space-y-6"
      @submit.prevent="handleSubmit"
    >
      <!-- Theme -->
      <div class="space-y-2">
        <label class="block text-sm font-medium text-neutral-800">{{ tx("选题 / 主题 *") }}</label>
        <textarea
          v-model="theme"
          rows="3"
          required
          maxlength="2000"
          :placeholder="tx('例：为什么越自律的人越容易陷入内耗？或粘贴参考文案内容...')"
          class="w-full rounded-xl bg-white border border-neutral-200 focus:border-blue-700 px-4 py-3 text-sm text-neutral-900 placeholder-neutral-400 focus:outline-none"
        />
        <div class="flex flex-wrap items-center gap-1.5 text-xs">
          <span class="text-neutral-400">{{ tx("示例：") }}</span>
          <button
            v-for="sample in preferredTopic && store.options?.experiment_insights_enabled ? [preferredTopic, ...EXAMPLE_THEMES] : EXAMPLE_THEMES"
            :key="sample"
            type="button"
            class="px-2.5 py-1 rounded-sm bg-neutral-100 hover:bg-neutral-200 text-neutral-700 border border-neutral-200 transition-colors"
            @click="theme = sample"
          >
            {{ sample }}
          </button>
        </div>
      </div>

      <ExperimentPreferences v-if="store.options?.experiment_insights_enabled" ref="preferences"
        :style-name="styleName" @prioritize="preferredTopic = $event" />
      <ProductPicker v-model="productIds" />

      <CharacterCast v-model="character" compact>
        <p class="mb-2 text-sm font-medium text-neutral-800">{{ tx("谁来出镜（可选）") }}</p>
      </CharacterCast>

      <!-- Mode -->
      <div class="space-y-2">
        <label class="block text-sm font-medium text-neutral-800">{{ tx("写稿模式") }}</label>
        <div class="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
          <label
            v-for="m in store.options?.modes || []"
            :key="m.value"
            :class="[
              'flex items-center gap-2.5 px-3.5 py-2.5 rounded-xl border text-sm cursor-pointer transition-colors',
              mode === m.value
                ? 'bg-blue-50 border-blue-700 text-blue-700'
                : 'bg-white border-neutral-200 text-neutral-700 hover:border-neutral-200',
            ]"
          >
            <input v-model="mode" type="radio" :value="m.value" class="accent-blue-700" />
            <span>{{ txServer(m.label) }}</span>
          </label>
        </div>
      </div>

      <!-- Style / Character / Skill -->
      <div class="grid grid-cols-1 md:grid-cols-3 gap-4">
        <div class="space-y-1.5">
          <label for="select-style" class="block text-xs font-medium text-neutral-700">{{ tx("视频风格") }}</label>
          <select
            id="select-style"
            v-model="styleName"
            data-testid="style-select"
            class="w-full rounded-lg bg-white border border-neutral-200 px-3 py-2 text-sm text-neutral-900 focus:outline-none focus:border-blue-700"
          >
            <option value="">{{ tx("默认风格") }}</option>
            <option
              v-for="st in store.options?.styles || []"
              :key="st.value"
              :value="st.value"
              :title="txServer(st.description)"
            >
              {{ txServer(st.label) }}
            </option>
          </select>
          <p v-if="selectedStyle?.description" class="text-[11px] text-neutral-500 leading-relaxed">
            {{ txServer(selectedStyle.description) }}
          </p>
        </div>

        <div class="space-y-1.5">
          <div class="flex items-center justify-between">
            <label for="select-character" class="block text-xs font-medium text-neutral-700">{{ tx("固定主角（可选）") }}</label>
            <RouterLink to="/characters" class="text-[11px] text-blue-700 hover:underline">{{ tx("新建 / 管理角色") }}</RouterLink>
          </div>
          <select
            id="select-character"
            v-model="character"
            data-testid="character-select"
            class="w-full rounded-lg bg-white border border-neutral-200 px-3 py-2 text-sm text-neutral-900 focus:outline-none focus:border-blue-700"
          >
            <option value="">{{ tx("不指定角色") }}</option>
            <optgroup v-if="myCharacters.length" :label="tx('我的角色')">
              <option v-for="c in myCharacters" :key="c.value" :value="c.value" :title="c.description">
                {{ c.label }}
              </option>
            </optgroup>
            <optgroup :label="tx('示例角色')">
              <option v-for="c in exampleCharacters" :key="c.value" :value="c.value" :title="txServer(c.description)">
                {{ txServer(c.label) }}
              </option>
            </optgroup>
          </select>
          <p v-if="selectedCharacter?.description" class="text-[11px] text-neutral-500 leading-relaxed">
            {{ selectedCharacter.builtin === false ? selectedCharacter.description : txServer(selectedCharacter.description) }}
          </p>
        </div>

        <div class="space-y-1.5">
          <label for="select-skill" class="block text-xs font-medium text-neutral-700">{{ tx("创作技能包（可选）") }}</label>
          <select
            id="select-skill"
            v-model="skill"
            data-testid="skill-select"
            class="w-full rounded-lg bg-white border border-neutral-200 px-3 py-2 text-sm text-neutral-900 focus:outline-none focus:border-blue-700"
          >
            <option value="">{{ tx("默认通用") }}</option>
            <option
              v-for="sk in store.options?.skills || []"
              :key="sk.value"
              :value="sk.value"
              :title="txServer(sk.description)"
            >
              {{ txServer(sk.label) }}
            </option>
          </select>
          <p v-if="selectedSkill?.description" class="text-[11px] text-neutral-500 leading-relaxed">
            {{ txServer(selectedSkill.description) }}
          </p>
        </div>
      </div>

      <!-- Video model (Round 2) -->
      <div v-if="providers.length" class="space-y-1.5">
        <label for="select-provider" class="block text-xs font-medium text-neutral-700">{{ tx("视频模型") }}</label>
        <select
          id="select-provider"
          v-model="videoProvider"
          data-testid="provider-select"
          class="w-full rounded-lg bg-white border border-neutral-200 px-3 py-2 text-sm text-neutral-900 focus:outline-none focus:border-blue-700"
        >
          <option value="">{{ tx("默认（{0}）", [txServer(providers.find((p) => p.name === defaultProviderName)?.label || defaultProviderName)]) }}</option>
          <option v-for="p in providers" :key="p.name" :value="p.name">
            {{ tx("{0} · 约 ¥{1}/秒{2}", [txServer(p.label), p.cost_cny_per_sec.toFixed(2), p.available ? "" : tx("（未配置密钥）")]) }}
          </option>
        </select>
        <div
          v-if="selectedProvider"
          data-testid="provider-caps"
          class="flex flex-wrap gap-1.5 text-[11px] pt-1"
        >
          <span class="px-2 py-0.5 rounded-sm bg-neutral-100 text-neutral-700">{{ tx("时长 {0}", [durationText(selectedProvider)]) }}</span>
          <span class="px-2 py-0.5 rounded-sm bg-neutral-100 text-neutral-700">
            {{ selectedProvider.max_ref_images > 0 ? tx("角色参考图 ≤ {0} 张", [selectedProvider.max_ref_images]) : tx("单张首帧") }}
          </span>
          <span class="px-2 py-0.5 rounded-sm bg-neutral-100 text-neutral-700">{{ AUDIO_LABEL[selectedProvider.native_audio] }}</span>
          <span
            :class="[
              'px-2 py-0.5 rounded-sm',
              selectedProvider.price_verified ? 'bg-emerald-50 text-emerald-700' : 'bg-amber-50 text-amber-700',
            ]"
          >
            {{ selectedProvider.scene
              ? selectedProvider.price_verified ? tx("逐镜单价已按官方核实") : tx("逐镜单价为估算")
              : selectedProvider.price_verified ? tx("单价已按官方核实") : tx("单价为估算") }}
          </span>
          <span v-if="!selectedProvider.verified" class="px-2 py-0.5 rounded-sm bg-amber-50 text-amber-700">{{ tx("接口未核实") }}</span>
          <span v-if="!selectedProvider.available" class="px-2 py-0.5 rounded-sm bg-rose-50 text-rose-700">{{ tx("未配置密钥，生成会失败或回退") }}</span>
        </div>
        <p
          v-if="selectedProvider?.scene && !selectedProvider.scene.purchasable"
          class="text-xs text-amber-800"
          data-testid="scene-status"
        >
          {{ txServer(selectedProvider.scene.reason) }}
        </p>
        <p v-if="selectedProvider?.notes" class="text-[11px] text-neutral-400 leading-relaxed">{{ txServer(selectedProvider.notes) }}</p>
      </div>

      <div class="flex items-center justify-end gap-3 pt-2 border-t border-neutral-200">
        <button
          type="button"
          class="px-4 py-2 rounded-lg bg-neutral-100 hover:bg-neutral-200 text-neutral-700 text-sm"
          @click="router.push({ name: 'projects' })"
        >
          {{ tx("取消") }}
        </button>
        <button
          type="submit"
          :disabled="checking || store.submitting || !theme.trim()"
          class="px-6 py-2.5 rounded-lg bg-neutral-900 hover:bg-blue-700 disabled:bg-neutral-200 disabled:text-neutral-500 text-white text-sm font-medium transition-colors shadow-lg "
        >
          {{ store.submitting ? tx("正在提交...") : tx("开始写稿") }}
        </button>
      </div>
    </form>
  </div>
</template>
