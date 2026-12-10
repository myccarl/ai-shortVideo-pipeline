<script setup lang="ts">
import { computed, reactive, watch } from "vue";
import { shotNarrationLimit } from "@/types/web";
import type { UpdateShotPayload, WebShot } from "@/types/web";

const props = withDefaults(
  defineProps<{
    shots: WebShot[];
    submitting: boolean;
    canStartGeneration: boolean;
    /** Round 2：当前视频模型允许的时长（秒） */
    durations?: number[];
    charsPerSec?: number;
    providerLabel?: string;
    estimatedTotal?: number | null;
    budget?: number;
    overBudget?: boolean;
    priceVerified?: boolean;
  }>(),
  {
    durations: () => [5, 10],
    charsPerSec: 8.2,
    providerLabel: "",
    estimatedTotal: null,
    budget: 0,
    overBudget: false,
    priceVerified: true,
  },
);

const legacyToggle = computed(() => {
  const d = [...props.durations].sort((a, b) => a - b);
  return d.length === 2 && d[0] === 5 && d[1] === 10;
});

function snapDuration(sec: number): number {
  const allowed = props.durations.length ? props.durations : [5, 10];
  if (allowed.includes(sec)) return sec;
  return allowed.reduce((best, d) => (Math.abs(d - sec) < Math.abs(best - sec) ? d : best), allowed[0]);
}

const emit = defineEmits<{
  (event: "save-shot", index: number, payload: UpdateShotPayload): void;
  (event: "start-generation"): void;
}>();

interface ShotDraft {
  narration: string;
  visual_prompt: string;
  duration_sec: number;
}

const drafts = reactive<Record<number, ShotDraft>>({});

function syncDrafts(shots: WebShot[]): void {
  for (const s of shots) {
    drafts[s.index] = {
      narration: s.narration_segment || "",
      visual_prompt: s.kling_prompt || s.image_prompt || s.scene_summary || "",
      duration_sec: snapDuration(s.duration_sec),
    };
  }
}

watch(() => props.shots, syncDrafts, { immediate: true, deep: true });

function charLimitFor(durationSec: number): number {
  return shotNarrationLimit(durationSec, props.charsPerSec);
}

function charCount(text: string): number {
  return text.replace(/\s+/g, "").length;
}

function isOverLimit(index: number): boolean {
  const d = drafts[index];
  if (!d) return false;
  return charCount(d.narration) > charLimitFor(d.duration_sec);
}

function isDirty(shot: WebShot): boolean {
  const d = drafts[shot.index];
  if (!d) return false;
  const origVisual = shot.kling_prompt || shot.image_prompt || shot.scene_summary || "";
  return (
    d.narration !== (shot.narration_segment || "") ||
    d.visual_prompt !== origVisual ||
    d.duration_sec !== snapDuration(shot.duration_sec)
  );
}

function handleSave(shot: WebShot): void {
  const d = drafts[shot.index];
  if (!d || isOverLimit(shot.index)) return;
  emit("save-shot", shot.index, {
    narration: d.narration,
    visual_prompt: d.visual_prompt,
    duration_sec: d.duration_sec,
  });
}

function anyOverLimit(): boolean {
  return props.shots.some((s) => s.editable && isOverLimit(s.index));
}
</script>

<template>
  <div class="space-y-4">
    <div class="flex flex-wrap items-center justify-between gap-3 bg-slate-900/90 border border-slate-800 rounded-xl p-4">
      <div>
        <h2 class="text-base font-semibold text-slate-100">分镜编辑（共 {{ shots.length }} 段）</h2>
        <p class="text-xs text-slate-400 mt-0.5">
          <template v-if="legacyToggle">
            可逐段调整口播台词、画面提示词与时长（5 秒 ≤ 40 字，10 秒 ≤ 82 字），保存后开始逐段生成。
          </template>
          <template v-else>
            {{ providerLabel ? `当前模型：${providerLabel}，` : "" }}镜头时长可选
            {{ Math.min(...durations) }}–{{ Math.max(...durations) }} 秒，口播字数上限约每秒
            {{ charsPerSec }} 字，保存后开始逐段生成。
          </template>
        </p>
        <p v-if="estimatedTotal !== null" data-testid="estimate-banner" class="text-xs mt-1.5">
          <span class="text-slate-300">预估总费用 ¥{{ estimatedTotal.toFixed(2) }}</span>
          <span v-if="budget > 0" class="text-slate-400"> / 预算 ¥{{ budget.toFixed(2) }}</span>
          <span v-if="!priceVerified" class="text-amber-400">（单价为估算，以账单为准）</span>
          <span v-if="overBudget" class="block text-rose-400 font-medium">
            预估已超出项目预算，无法开始生成：请减少镜头、缩短时长或换更便宜的模型。
          </span>
        </p>
      </div>
      <button
        v-if="canStartGeneration"
        :disabled="submitting || anyOverLimit() || overBudget"
        class="px-5 py-2.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 disabled:bg-slate-700 disabled:text-slate-400 text-white text-sm font-medium transition-colors shadow-lg shadow-indigo-950/50"
        @click="emit('start-generation')"
      >
        {{ submitting ? "处理中..." : "开始逐段生成" }}
      </button>
    </div>

    <div class="space-y-3">
      <div
        v-for="shot in shots"
        :key="shot.index"
        class="bg-slate-900/80 border border-slate-800 rounded-xl p-4 space-y-3"
      >
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="flex items-center gap-2">
            <span class="px-2 py-0.5 rounded bg-indigo-500/20 text-indigo-300 text-xs font-mono font-semibold">
              镜头 #{{ shot.clip_no }}
            </span>
            <span class="text-xs text-slate-400">预估 ¥{{ shot.estimated_cost_cny.toFixed(2) }}</span>
            <span
              v-if="!shot.editable"
              class="px-2 py-0.5 rounded bg-slate-800 text-slate-400 text-[11px]"
            >
              已锁定 / 不可改
            </span>
          </div>

          <div class="flex items-center gap-2">
            <span class="text-xs text-slate-400">时长：</span>
            <select
              v-if="!legacyToggle && drafts[shot.index]"
              v-model.number="drafts[shot.index].duration_sec"
              :disabled="!shot.editable"
              data-testid="duration-select"
              class="rounded-lg bg-slate-800 border border-slate-700 px-2 py-1 text-xs text-slate-100 focus:outline-none focus:border-indigo-500 disabled:opacity-50"
            >
              <option v-for="d in durations" :key="d" :value="d">{{ d }} 秒</option>
            </select>
            <div v-else class="inline-flex rounded-lg border border-slate-700 overflow-hidden text-xs">
              <button
                type="button"
                :disabled="!shot.editable"
                :class="[
                  'px-2.5 py-1 transition-colors',
                  drafts[shot.index]?.duration_sec === 5
                    ? 'bg-indigo-600 text-white'
                    : 'bg-slate-800 text-slate-300 hover:bg-slate-700',
                  !shot.editable ? 'opacity-50 cursor-not-allowed' : '',
                ]"
                @click="drafts[shot.index].duration_sec = 5"
              >
                5秒
              </button>
              <button
                type="button"
                :disabled="!shot.editable"
                :class="[
                  'px-2.5 py-1 transition-colors',
                  drafts[shot.index]?.duration_sec === 10
                    ? 'bg-indigo-600 text-white'
                    : 'bg-slate-800 text-slate-300 hover:bg-slate-700',
                  !shot.editable ? 'opacity-50 cursor-not-allowed' : '',
                ]"
                @click="drafts[shot.index].duration_sec = 10"
              >
                10秒
              </button>
            </div>
          </div>
        </div>

        <div class="grid grid-cols-1 lg:grid-cols-2 gap-3">
          <div>
            <div class="flex items-center justify-between text-xs mb-1">
              <label class="text-slate-300 font-medium">口播台词</label>
              <span
                :class="[
                  'font-mono',
                  isOverLimit(shot.index) ? 'text-rose-400 font-semibold' : 'text-slate-400',
                ]"
              >
                {{ charCount(drafts[shot.index]?.narration || "") }} /
                {{ charLimitFor(drafts[shot.index]?.duration_sec || 5) }} 字
              </span>
            </div>
            <textarea
              v-if="drafts[shot.index]"
              v-model="drafts[shot.index].narration"
              :disabled="!shot.editable"
              rows="3"
              placeholder="输入本段口播台词..."
              :class="[
                'w-full rounded-lg bg-slate-950/80 border px-3 py-2 text-sm text-slate-100 placeholder-slate-500 focus:outline-none',
                isOverLimit(shot.index)
                  ? 'border-rose-500 focus:border-rose-400'
                  : 'border-slate-700 focus:border-indigo-500',
                !shot.editable ? 'opacity-60 cursor-not-allowed' : '',
              ]"
            />
            <p v-if="isOverLimit(shot.index)" class="text-xs text-rose-400 mt-1">
              超出 {{ drafts[shot.index].duration_sec }} 秒镜头口播字数上限（{{
                charLimitFor(drafts[shot.index].duration_sec)
              }} 字），请精简{{ legacyToggle ? "或切换为 10 秒" : "或加长镜头时长" }}。
            </p>
          </div>

          <div>
            <div class="flex items-center justify-between text-xs mb-1">
              <label class="text-slate-300 font-medium">画面描述 / 生成提示词</label>
              <span class="text-slate-500">支持中英文</span>
            </div>
            <textarea
              v-if="drafts[shot.index]"
              v-model="drafts[shot.index].visual_prompt"
              :disabled="!shot.editable"
              rows="3"
              placeholder="描述镜头构图、主体动作、光线氛围..."
              :class="[
                'w-full rounded-lg bg-slate-950/80 border border-slate-700 px-3 py-2 text-sm text-slate-100 placeholder-slate-500 focus:outline-none focus:border-indigo-500',
                !shot.editable ? 'opacity-60 cursor-not-allowed' : '',
              ]"
            />
          </div>
        </div>

        <div v-if="shot.editable" class="flex items-center justify-end gap-2">
          <span v-if="isDirty(shot)" class="text-xs text-amber-400">有未保存更改</span>
          <button
            type="button"
            :disabled="submitting || !isDirty(shot) || isOverLimit(shot.index)"
            class="px-3.5 py-1.5 rounded-lg bg-slate-800 hover:bg-indigo-600 disabled:bg-slate-800/50 disabled:text-slate-500 text-slate-100 text-xs font-medium border border-slate-700 transition-colors"
            @click="handleSave(shot)"
          >
            保存本段修改
          </button>
        </div>
      </div>
    </div>
  </div>
</template>
