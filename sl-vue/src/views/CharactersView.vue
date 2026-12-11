<script setup lang="ts">
import { computed, onMounted, reactive, ref } from "vue";
import {
  adoptTurnaroundCandidate,
  buildAuthorizedAssetUrl,
  extractApiError,
  fetchCharacterLibrary,
  patchCharacterAsset,
  requestTurnaround,
  uploadCharacterAsset,
} from "@/api/webApi";
import type { CharacterLibraryResponse, TurnaroundCandidate } from "@/types/web";

const lib = ref<CharacterLibraryResponse | null>(null);
const loading = ref(false);
const busy = ref("");
const error = ref("");
const notice = ref("");
const activeKey = ref("");

const uploadView = reactive<Record<string, string>>({});
const turnaroundViews = reactive<Record<string, string[]>>({});
const quote = reactive<Record<string, number | null>>({});
const candidates = reactive<Record<string, TurnaroundCandidate[]>>({});

const active = computed(() => lib.value?.characters.find((c) => c.key === activeKey.value) ?? null);
const viewLabel = (v: string) => lib.value?.views.find((x) => x.value === v)?.label ?? v;

async function load(): Promise<void> {
  loading.value = true;
  error.value = "";
  try {
    lib.value = await fetchCharacterLibrary();
    for (const c of lib.value.characters) {
      uploadView[c.key] ||= "front";
      turnaroundViews[c.key] ||= ["front", "three_quarter", "side"];
    }
    if (!activeKey.value && lib.value.characters.length) activeKey.value = lib.value.characters[0].key;
  } catch (err) {
    error.value = extractApiError(err, "加载角色库失败");
  } finally {
    loading.value = false;
  }
}

onMounted(load);

async function onUpload(key: string, ev: Event): Promise<void> {
  const input = ev.target as HTMLInputElement;
  const file = input.files?.[0];
  if (!file) return;
  busy.value = "upload";
  error.value = "";
  try {
    await uploadCharacterAsset(key, uploadView[key] || "front", file);
    notice.value = `已上传 ${file.name}`;
    await load();
  } catch (err) {
    error.value = extractApiError(err, "上传失败");
  } finally {
    busy.value = "";
    input.value = "";
  }
}

async function toggle(assetId: string, enabled: boolean): Promise<void> {
  busy.value = assetId;
  try {
    await patchCharacterAsset(assetId, { enabled });
    await load();
  } catch (err) {
    error.value = extractApiError(err, "更新失败");
  } finally {
    busy.value = "";
  }
}

async function askQuote(key: string): Promise<void> {
  busy.value = "quote";
  error.value = "";
  try {
    const r = await requestTurnaround(key, turnaroundViews[key] || [], false);
    quote[key] = r.estimated_cost_cny;
  } catch (err) {
    error.value = extractApiError(err, "报价失败");
  } finally {
    busy.value = "";
  }
}

async function confirmTurnaround(key: string): Promise<void> {
  busy.value = "turnaround";
  error.value = "";
  try {
    const r = await requestTurnaround(key, turnaroundViews[key] || [], true);
    candidates[key] = r.candidates || [];
    quote[key] = null;
  } catch (err) {
    error.value = extractApiError(err, "生成三视图失败");
  } finally {
    busy.value = "";
  }
}

async function adopt(key: string, cand: TurnaroundCandidate): Promise<void> {
  busy.value = cand.candidate;
  try {
    await adoptTurnaroundCandidate(key, cand.candidate, cand.view);
    candidates[key] = (candidates[key] || []).filter((c) => c.candidate !== cand.candidate);
    notice.value = `已把「${viewLabel(cand.view)}」加入参考图`;
    await load();
  } catch (err) {
    error.value = extractApiError(err, "采纳失败");
  } finally {
    busy.value = "";
  }
}

function toggleView(key: string, v: string): void {
  const list = turnaroundViews[key] || [];
  turnaroundViews[key] = list.includes(v) ? list.filter((x) => x !== v) : [...list, v];
  quote[key] = null;
}
</script>

<template>
  <div class="max-w-6xl mx-auto space-y-5">
    <div>
      <h1 class="text-2xl font-bold text-neutral-900">角色资产库</h1>
      <p class="text-sm text-neutral-500 mt-1">
        为固定主角准备多角度参考图。支持多参考图的视频模型（如可灵 4.0 Flash）会按「正面 → 3/4 侧 → 侧面 → 半身」的顺序带上启用的图，保持跨镜头一致。
      </p>
    </div>

    <div v-if="error" class="rounded-xl bg-amber-50 border border-amber-200 px-4 py-3 text-sm text-amber-700">{{ error }}</div>
    <div v-if="notice" class="rounded-xl bg-emerald-50 border border-emerald-200 px-4 py-2 text-xs text-emerald-700">{{ notice }}</div>

    <div v-if="loading && !lib" class="text-sm text-neutral-500">加载中...</div>

    <div v-if="lib" class="grid grid-cols-1 lg:grid-cols-12 gap-5 items-start">
      <aside class="lg:col-span-3 bg-white border border-neutral-200 rounded-xl p-2 space-y-1">
        <button
          v-for="c in lib.characters"
          :key="c.key"
          type="button"
          :class="[
            'w-full text-left px-3 py-2 rounded-lg text-sm transition-colors',
            activeKey === c.key ? 'bg-[#0b57d0]/25 text-[#0b57d0]' : 'text-neutral-700 hover:bg-neutral-100',
          ]"
          @click="activeKey = c.key"
        >
          <div class="font-medium">{{ c.display_name }}</div>
          <div class="text-[11px] text-neutral-500">已启用 {{ c.enabled_count }} 张参考图</div>
        </button>
      </aside>

      <section v-if="active" class="lg:col-span-9 space-y-4">
        <div class="bg-white border border-neutral-200 rounded-xl p-4 space-y-3">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <h2 class="text-base font-semibold text-neutral-900">{{ active.display_name }} · 参考图</h2>
            <span v-if="!active.db_available" class="text-[11px] text-amber-700">数据库不可用，仅显示 characters.yaml 中的图，暂不能上传</span>
          </div>
          <p class="text-xs text-neutral-500 leading-relaxed">{{ active.description }}</p>

          <div class="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 gap-3" data-testid="asset-grid">
            <div
              v-for="a in active.assets"
              :key="a.id"
              :class="['rounded-lg border overflow-hidden bg-white', a.enabled ? 'border-neutral-200' : 'border-neutral-200 opacity-50']"
            >
              <div class="aspect-[3/4] bg-white flex items-center justify-center">
                <img v-if="a.url" :src="buildAuthorizedAssetUrl(a.url)" :alt="a.view_label || a.view" class="w-full h-full object-cover" />
                <span v-else class="text-[11px] text-neutral-400 px-2 text-center">characters.yaml</span>
              </div>
              <div class="px-2 py-1.5 flex items-center justify-between gap-1 text-[11px]">
                <span class="text-neutral-700">{{ a.view_label || viewLabel(a.view) }}<span class="text-neutral-400"> · {{ a.source === "generated" ? "生成" : a.source === "yaml" ? "预置" : "上传" }}</span></span>
                <button
                  v-if="!String(a.id).startsWith('yaml:')"
                  type="button"
                  :disabled="busy === a.id"
                  class="px-1.5 py-0.5 rounded bg-neutral-100 hover:bg-neutral-200 text-neutral-800"
                  @click="toggle(a.id, !a.enabled)"
                >
                  {{ a.enabled ? "停用" : "启用" }}
                </button>
              </div>
            </div>
          </div>

          <div v-if="active.db_available" class="flex flex-wrap items-center gap-2 pt-2 border-t border-neutral-200 text-xs">
            <span class="text-neutral-500">上传新参考图：</span>
            <select v-model="uploadView[active.key]" class="rounded bg-neutral-100 border border-neutral-200 px-2 py-1 text-neutral-900">
              <option v-for="v in lib.views" :key="v.value" :value="v.value">{{ v.label }}</option>
            </select>
            <label class="px-3 py-1 rounded-lg bg-[#0b57d0] hover:bg-[#0842a0] text-white cursor-pointer">
              {{ busy === "upload" ? "上传中..." : "选择图片" }}
              <input type="file" accept="image/png,image/jpeg,image/webp" class="hidden" data-testid="asset-upload" @change="onUpload(active.key, $event)" />
            </label>
            <span class="text-neutral-400">PNG / JPG / WEBP，≤ 15MB；请勿上传真人照片或无授权图片</span>
          </div>
        </div>

        <div v-if="active.db_available" class="bg-white border border-neutral-200 rounded-xl p-4 space-y-3">
          <h3 class="text-sm font-semibold text-neutral-900">一键生成多视角（文生图，按次计费）</h3>
          <div class="flex flex-wrap gap-1.5 text-xs">
            <button
              v-for="v in lib.views"
              :key="v.value"
              type="button"
              :class="[
                'px-2.5 py-1 rounded-full border',
                (turnaroundViews[active.key] || []).includes(v.value)
                  ? 'bg-[#0b57d0]/25 border-[#0b57d0] text-[#0b57d0]'
                  : 'bg-white border-neutral-200 text-neutral-700',
              ]"
              @click="toggleView(active.key, v.value)"
            >
              {{ v.label }}
            </button>
          </div>
          <div class="flex flex-wrap items-center gap-2 text-xs">
            <button
              type="button"
              :disabled="busy !== '' || !(turnaroundViews[active.key] || []).length"
              class="px-3 py-1.5 rounded-lg bg-neutral-100 hover:bg-neutral-200 text-neutral-900 border border-neutral-200 disabled:opacity-50"
              @click="askQuote(active.key)"
            >
              先看报价
            </button>
            <template v-if="quote[active.key] != null">
              <span class="text-neutral-700" data-testid="turnaround-quote">将生成 {{ (turnaroundViews[active.key] || []).length }} 张，预计 ¥{{ quote[active.key]!.toFixed(2) }}</span>
              <button
                type="button"
                :disabled="busy !== ''"
                class="px-3 py-1.5 rounded-lg bg-[#0b57d0] hover:bg-[#0842a0] text-white disabled:opacity-50"
                @click="confirmTurnaround(active.key)"
              >
                {{ busy === "turnaround" ? "生成中（约 1 分钟）..." : "确认生成" }}
              </button>
            </template>
          </div>
          <div v-if="(candidates[active.key] || []).length" class="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 gap-3">
            <div v-for="c in candidates[active.key]" :key="c.candidate || c.view" class="rounded-lg border border-neutral-200 bg-white overflow-hidden">
              <div class="aspect-[3/4] bg-white flex items-center justify-center">
                <img v-if="c.url" :src="buildAuthorizedAssetUrl(c.url)" :alt="c.view" class="w-full h-full object-cover" />
                <span v-else class="text-[11px] text-rose-700 px-2 text-center">生成失败：{{ c.error }}</span>
              </div>
              <div class="px-2 py-1.5 flex items-center justify-between text-[11px]">
                <span class="text-neutral-700">{{ viewLabel(c.view) }}</span>
                <button
                  v-if="c.candidate"
                  type="button"
                  :disabled="busy === c.candidate"
                  class="px-1.5 py-0.5 rounded bg-emerald-600 hover:bg-emerald-500 text-white"
                  @click="adopt(active.key, c)"
                >
                  采纳
                </button>
              </div>
            </div>
          </div>
        </div>
      </section>
    </div>
  </div>
</template>
