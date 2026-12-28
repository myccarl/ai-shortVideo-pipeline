<script setup lang="ts">
import { locale, tx } from "@/i18n";
import { computed, ref } from "vue";
import type { ClipNodeData } from "@/types/clip_node";
import { formatClipStatus } from "@/types/web";

const HINT_LABELS: Array<{ key: string; label: string; group: string }> = [
  { key: "closer_shot", label: tx("人物近"), group: tx("镜头") },
  { key: "wider_shot", label: tx("镜头远"), group: tx("镜头") },
  { key: "more_realistic", label: tx("更真实"), group: tx("风格") },
  { key: "more_dramatic", label: tx("更戏剧"), group: tx("风格") },
  { key: "no_text", label: tx("不要文字"), group: tx("约束") },
  { key: "brighter", label: tx("亮一点"), group: tx("光线") },
  { key: "darker", label: tx("暗一点"), group: tx("光线") },
  { key: "warmer_tone", label: tx("暖色调"), group: tx("光线") },
  { key: "cooler_tone", label: tx("冷色调"), group: tx("光线") },
  { key: "more_motion", label: tx("更动态"), group: tx("运动") },
  { key: "static_shot", label: tx("固定镜头"), group: tx("运动") },
  { key: "different_character", label: tx("换主角"), group: tx("高级") },
  { key: "different_scene", label: tx("换场景"), group: tx("高级") },
];

const props = withDefaults(
  defineProps<{
    clip: ClipNodeData;
    theme?: "light" | "dark";
  }>(),
  { theme: "light" },
);

const emit = defineEmits<{
  (event: "continue"): void;
  (event: "regenerate", payload: { hints: string[]; customNote: string }): void;
  (event: "cancel"): void;
}>();

const isDark = computed(() => props.theme === "dark");
const selectedHints = ref<Set<string>>(new Set());
const customNote = ref("");
const mode = ref<"idle" | "regen">("idle");
const regenerateLabel = computed(() => {
  const count = selectedHints.value.size;
  if (locale === "ru" && count === 0) return tx("重新生成");
  const note = locale === "ru" ? customNote.value.trim() : customNote.value;
  return tx("提交重生（{0} hints{1}）", [count, note ? tx(" + 备注") : ""]);
});

const groups = computed(() => {
  const grouped = new Map<string, typeof HINT_LABELS>();
  for (const hint of HINT_LABELS) {
    if (!grouped.has(hint.group)) grouped.set(hint.group, []);
    grouped.get(hint.group)!.push(hint);
  }
  return Array.from(grouped.entries());
});

function toggleHint(key: string): void {
  const next = new Set(selectedHints.value);
  if (next.has(key)) next.delete(key);
  else next.add(key);
  selectedHints.value = next;
}

function submitRegen(): void {
  emit("regenerate", {
    hints: Array.from(selectedHints.value),
    customNote: customNote.value.trim(),
  });
  selectedHints.value = new Set();
  customNote.value = "";
  mode.value = "idle";
}
</script>

<template>
  <div
    :class="[
      'border rounded-xl p-4',
      isDark ? 'bg-slate-900/90 border-slate-800 text-slate-100' : 'bg-white border-stone-200 text-stone-800',
    ]"
  >
    <div class="flex items-center justify-between mb-3">
      <h3 :class="['text-sm ', isDark ? 'text-slate-100' : 'text-stone-800']">{{ tx("审核操作") }}</h3>
      <span :class="['text-xs', isDark ? 'text-slate-400' : 'text-stone-400']">
        {{ tx("镜头 {0} · {1}", [props.clip.seq, formatClipStatus(props.clip.review.status)]) }}
      </span>
    </div>

    <div v-if="mode === 'idle'" class="flex gap-2">
      <button
        :disabled="!props.clip.ops.can_continue"
        :class="[
          'flex-1 px-3 py-2 bg-emerald-600 text-white text-sm rounded-lg hover:bg-emerald-500 transition-colors disabled:cursor-not-allowed',
          isDark ? 'disabled:bg-slate-800 disabled:text-slate-500' : 'disabled:bg-stone-300',
        ]"
        @click="emit('continue')"
      >
        {{ tx("1.继续") }}
      </button>
      <button
        :disabled="!props.clip.ops.can_regenerate"
        :class="[
          'flex-1 px-3 py-2 bg-amber-600 text-white text-sm rounded-lg hover:bg-amber-500 transition-colors disabled:cursor-not-allowed',
          isDark ? 'disabled:bg-slate-800 disabled:text-slate-500' : 'disabled:bg-stone-300',
        ]"
        @click="mode = 'regen'"
      >
        {{ tx("2.重新生成") }}
      </button>
      <button
        :disabled="!props.clip.ops.can_cancel"
        :class="[
          'flex-1 px-3 py-2 text-white text-sm rounded-lg transition-colors disabled:cursor-not-allowed',
          isDark
            ? 'bg-slate-700 hover:bg-slate-600 disabled:bg-slate-800 disabled:text-slate-500'
            : 'bg-stone-600 hover:bg-stone-700 disabled:bg-stone-300',
        ]"
        @click="emit('cancel')"
      >
        {{ tx("3.取消") }}
      </button>
    </div>

    <div v-else class="space-y-3">
      <div v-for="[group, items] in groups" :key="group">
        <div :class="['text-xs mb-1', isDark ? 'text-slate-400' : 'text-stone-500']">{{ group }}</div>
        <div class="flex flex-wrap gap-1.5">
          <button
            v-for="hint in items"
            :key="hint.key"
            :class="[
              'px-2.5 py-1 text-xs border rounded-lg transition-colors',
              selectedHints.has(hint.key)
                ? 'bg-indigo-600 text-white border-indigo-500'
                : isDark
                  ? 'bg-slate-950/80 text-slate-300 border-slate-700 hover:border-indigo-400'
                  : 'bg-white text-stone-700 border-stone-300 hover:border-brand-400',
            ]"
            @click="toggleHint(hint.key)"
          >
            {{ hint.label }}
          </button>
        </div>
      </div>

      <div>
        <div :class="['text-xs mb-1', isDark ? 'text-slate-400' : 'text-stone-500']">{{ tx("自由备注（可选）") }}</div>
        <input
          v-model="customNote"
          type="text"
          :placeholder="tx('例：换成办公室场景')"
          :class="[
            'w-full border rounded-lg px-3 py-1.5 text-sm focus:outline-none',
            isDark
              ? 'bg-slate-950 border-slate-700 text-slate-100 placeholder-slate-500 focus:border-indigo-500'
              : 'bg-white border-stone-300 text-stone-800 focus:border-brand-500',
          ]"
        />
      </div>

      <div class="flex gap-2">
        <button
          class="flex-1 px-3 py-2 bg-indigo-600 text-white text-sm rounded-lg hover:bg-indigo-500 transition-colors"
          @click="submitRegen"
        >
          {{ regenerateLabel }}
        </button>
        <button
          :class="[
            'px-3 py-2 text-sm rounded-lg transition-colors',
            isDark
              ? 'bg-slate-800 text-slate-300 hover:bg-slate-700'
              : 'bg-stone-200 text-stone-700 hover:bg-stone-300',
          ]"
          @click="mode = 'idle'"
        >
          {{ tx("返回") }}
        </button>
      </div>
    </div>
  </div>
</template>
