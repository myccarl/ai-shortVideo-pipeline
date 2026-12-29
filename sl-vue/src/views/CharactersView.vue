<script setup lang="ts">
import { tx, txServer } from "@/i18n";
import { computed, onMounted, reactive, ref } from "vue";
import {
  adoptTurnaroundCandidate,
  buildAuthorizedAssetUrl,
  copyCharacter,
  createCharacter,
  deleteCharacter,
  extractApiError,
  fetchCharacterLibrary,
  patchCharacterAsset,
  requestTurnaround,
  updateCharacter,
  uploadCharacterAsset,
  uploadCharacterConsent,
} from "@/api/webApi";
import type {
  CharacterInput,
  CharacterLibraryItem,
  CharacterLibraryResponse,
  CharacterProfileFields,
  TurnaroundCandidate,
} from "@/types/web";

const NEW = "__new__";

function portrait(c: CharacterLibraryItem): string {
  const url = c.assets.find((a) => a.enabled && a.url)?.url;
  return url ? buildAuthorizedAssetUrl(`${url}?thumb=1`) : "";
}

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

const isNew = computed(() => activeKey.value === NEW);
const active = computed(() => lib.value?.characters.find((c) => c.key === activeKey.value) ?? null);
const mine = computed(() => (lib.value?.characters || []).filter((c) => !c.builtin));
const examples = computed(() => (lib.value?.characters || []).filter((c) => c.builtin));
const viewLabel = (v: string, label?: string) =>
  txServer(label || lib.value?.views.find((x) => x.value === v)?.label || v);
const editable = computed(() => isNew.value || (!!active.value && !active.value.builtin));
const canGenerate = computed(() => !!active.value && !active.value.builtin && active.value.usable);

function emptyProfile(): CharacterProfileFields {
  return {
    identity: { age: "", profession: "", personality: "" },
    appearance: { hair: "", face: "", body: "" },
    wardrobe: { casual: "", formal: "", winter: "" },
    voice: { tts_id: "", pace: "", emotion: "" },
    props: { items: [] },
  };
}

const form = reactive<CharacterInput & { propsText: string }>({
  display_name: "",
  visual_tags: "",
  description: "",
  kind: "fictional",
  profile: emptyProfile(),
  propsText: "",
});

const consentForm = reactive({ signer: "", scope: "", confirmed: false });
const consentFile = ref<File | null>(null);

function fillForm(c: CharacterLibraryItem | null): void {
  const p = c?.profile ?? emptyProfile();
  // Localize the read-only examples. Copied or custom characters retain their original prompts.
  const display = c?.builtin ? tx : (value: string) => value;
  form.display_name = display(c?.display_name ?? "");
  form.visual_tags = display(c?.visual_tags ?? "");
  form.description = display(c?.description ?? "");
  form.kind = c?.kind ?? "fictional";
  form.profile = JSON.parse(JSON.stringify({ ...emptyProfile(), ...p }));
  const items = p.props?.items || [];
  form.propsText = c?.builtin ? tx(items.join("、")) : items.join(tx("、"));
  if (c?.builtin) {
    const groups: Record<string, string>[] = [form.profile.identity, form.profile.appearance, form.profile.wardrobe];
    for (const group of groups) {
      for (const key in group) group[key] = tx(group[key]);
    }
  }
  consentForm.signer = "";
  consentForm.scope = "";
  consentForm.confirmed = false;
  consentFile.value = null;
}

function select(key: string): void {
  activeKey.value = key;
  error.value = "";
  notice.value = "";
  fillForm(key === NEW ? null : (lib.value?.characters.find((c) => c.key === key) ?? null));
}

async function load(selectKey?: string): Promise<void> {
  loading.value = true;
  try {
    lib.value = await fetchCharacterLibrary();
    for (const c of lib.value.characters) {
      uploadView[c.key] ||= "front";
      turnaroundViews[c.key] ||= ["front", "three_quarter", "side"];
    }
    const next = selectKey ?? activeKey.value;
    const exists = next === NEW || lib.value.characters.some((c) => c.key === next);
    select(exists && next ? next : (mine.value[0]?.key ?? lib.value.characters[0]?.key ?? NEW));
  } catch (err) {
    error.value = extractApiError(err, tx("加载角色库失败"));
  } finally {
    loading.value = false;
  }
}

onMounted(() => load());

function payload(): CharacterInput {
  const items = form.propsText
    .split(/[、,，\n]/)
    .map((s) => s.trim())
    .filter(Boolean);
  return {
    display_name: form.display_name.trim(),
    visual_tags: form.visual_tags.trim(),
    description: form.description.trim(),
    kind: form.kind,
    profile: { ...form.profile, props: { items } },
  };
}

async function save(): Promise<void> {
  busy.value = "save";
  error.value = "";
  try {
    if (isNew.value) {
      const c = await createCharacter(payload());
      await load(c.key);
      notice.value =
        c.kind === "real_person"
          ? tx("已创建「{0}」。真人角色要先在下方上传本人授权，才能用来生成。", [c.display_name])
          : tx("已创建「{0}」。下一步：上传参考图，或用「一键生成多视角」从文字描述生成定妆照。", [c.display_name]);
    } else if (active.value) {
      const c = await updateCharacter(active.value.key, payload());
      await load(c.key);
      notice.value = tx("已保存");
    }
  } catch (err) {
    error.value = extractApiError(err, tx("保存失败"));
  } finally {
    busy.value = "";
  }
}

async function duplicate(key: string): Promise<void> {
  busy.value = "copy";
  error.value = "";
  try {
    const c = await copyCharacter(key);
    await load(c.key);
    notice.value = tx("已复制为「{0}」，可以直接修改", [txServer(c.display_name)]);
  } catch (err) {
    error.value = extractApiError(err, tx("复制失败"));
  } finally {
    busy.value = "";
  }
}

async function remove(c: CharacterLibraryItem): Promise<void> {
  if (!window.confirm(tx("删除角色「{0}」？已经用它做的项目不受影响，但新项目不能再选它。", [c.display_name]))) return;
  busy.value = "delete";
  error.value = "";
  try {
    await deleteCharacter(c.key);
    activeKey.value = "";
    await load();
    notice.value = tx("已删除「{0}」", [c.display_name]);
  } catch (err) {
    error.value = extractApiError(err, tx("删除失败"));
  } finally {
    busy.value = "";
  }
}

function onConsentFile(ev: Event): void {
  consentFile.value = (ev.target as HTMLInputElement).files?.[0] ?? null;
}

async function submitConsent(key: string): Promise<void> {
  if (!consentFile.value) {
    error.value = tx("请选择授权文件");
    return;
  }
  busy.value = "consent";
  error.value = "";
  try {
    await uploadCharacterConsent(key, { ...consentForm }, consentFile.value);
    await load(key);
    notice.value = tx("授权已记录，这个角色现在可以用来生成了");
  } catch (err) {
    error.value = extractApiError(err, tx("上传授权失败"));
  } finally {
    busy.value = "";
  }
}

async function onUpload(key: string, ev: Event): Promise<void> {
  const input = ev.target as HTMLInputElement;
  const file = input.files?.[0];
  if (!file) return;
  busy.value = "upload";
  error.value = "";
  try {
    await uploadCharacterAsset(key, uploadView[key] || "front", file);
    await load(key);
    notice.value = tx("已上传 {0}", [file.name]);
  } catch (err) {
    error.value = extractApiError(err, tx("上传失败"));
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
    error.value = extractApiError(err, tx("更新失败"));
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
    error.value = extractApiError(err, tx("报价失败"));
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
    error.value = extractApiError(err, tx("生成多视角失败"));
  } finally {
    busy.value = "";
  }
}

async function adopt(key: string, cand: TurnaroundCandidate): Promise<void> {
  busy.value = cand.candidate;
  try {
    await adoptTurnaroundCandidate(key, cand.candidate, cand.view);
    candidates[key] = (candidates[key] || []).filter((c) => c.candidate !== cand.candidate);
    await load(key);
    notice.value = tx("已把「{0}」加入参考图", [viewLabel(cand.view)]);
  } catch (err) {
    error.value = extractApiError(err, tx("采纳失败"));
  } finally {
    busy.value = "";
  }
}

function toggleView(key: string, v: string): void {
  const list = turnaroundViews[key] || [];
  turnaroundViews[key] = list.includes(v) ? list.filter((x) => x !== v) : [...list, v];
  quote[key] = null;
}

const inputCls =
  "w-full rounded-lg bg-white border border-neutral-200 px-3 py-2 text-sm text-neutral-900 focus:outline-none focus:border-blue-700 disabled:bg-neutral-50 disabled:text-neutral-500";
</script>

<template>
  <div class="max-w-6xl mx-auto space-y-5">
    <div>
      <h1 class="font-serif text-[34px] leading-tight text-neutral-900">{{ tx("角色库") }}</h1>
      <p class="text-sm text-neutral-500 mt-1">
        {{ tx("建立你自己的角色：品牌 IP、店主、短剧演员都可以。新建项目时选它作为固定主角，跨镜头保持长相一致。示例角色只读，可以复制一份再改。") }}
      </p>
    </div>

    <div v-if="error" class="rounded-xl bg-amber-50 border border-amber-200 px-4 py-3 text-sm text-amber-700" data-testid="char-error">{{ error }}</div>
    <div v-if="notice" class="rounded-xl bg-emerald-50 border border-emerald-200 px-4 py-2 text-xs text-emerald-700" data-testid="char-notice">{{ notice }}</div>

    <div v-if="loading && !lib" class="text-sm text-neutral-500">{{ tx("加载中...") }}</div>

    <div v-if="lib" class="grid grid-cols-1 lg:grid-cols-12 gap-5 items-start">
      <aside class="lg:col-span-3 bg-white border border-neutral-200 rounded-xl p-2 space-y-1">
        <button
          type="button"
          data-testid="new-character"
          :class="[
            'w-full text-left px-3 py-2 rounded-lg text-sm font-medium transition-colors',
            isNew ? 'bg-neutral-900 text-white' : 'border border-neutral-900 text-neutral-900 hover:bg-neutral-900 hover:text-white',
          ]"
          @click="select(NEW)"
        >
          {{ tx("+ 新建角色") }}
        </button>

        <div class="px-3 pt-2 pb-1 text-[11px] font-medium text-neutral-400">{{ tx("我的角色") }}</div>
        <p v-if="!mine.length" class="px-3 pb-1 text-[11px] text-neutral-400">{{ tx("还没有，点上面新建，或复制一个示例") }}</p>
        <button
          v-for="c in mine"
          :key="c.key"
          type="button"
          :class="[
            'flex w-full items-center gap-3 p-2 text-left text-sm transition-colors',
            activeKey === c.key ? 'border-l-2 border-gold-500 bg-neutral-100 text-neutral-900' : 'text-neutral-700 hover:bg-neutral-100',
          ]"
          @click="select(c.key)"
        >
          <img v-if="portrait(c)" :src="portrait(c)" alt="" class="h-16 w-12 shrink-0 object-cover object-top" />
          <div v-else class="h-16 w-12 shrink-0 bg-neutral-200" />
          <div class="min-w-0">
          <div class="font-medium flex items-center gap-1.5">
            {{ c.display_name }}
            <span v-if="c.kind === 'real_person'" class="text-[10px] px-1 rounded bg-neutral-100 text-neutral-600">{{ tx("真人") }}</span>
            <span v-if="!c.usable" class="text-[10px] px-1 rounded bg-amber-100 text-amber-700">{{ tx("待授权") }}</span>
          </div>
          <div class="text-[11px] text-neutral-500">{{ tx("已启用 {0} 张参考图", [c.enabled_count]) }}</div>
          </div>
        </button>

        <div class="px-3 pt-2 pb-1 text-[11px] font-medium text-neutral-400">{{ tx("示例角色（只读）") }}</div>
        <button
          v-for="c in examples"
          :key="c.key"
          type="button"
          :class="[
            'flex w-full items-center gap-3 p-2 text-left text-sm transition-colors',
            activeKey === c.key ? 'border-l-2 border-gold-500 bg-neutral-100 text-neutral-900' : 'text-neutral-700 hover:bg-neutral-100',
          ]"
          @click="select(c.key)"
        >
          <img v-if="portrait(c)" :src="portrait(c)" alt="" class="h-16 w-12 shrink-0 object-cover object-top" />
          <div v-else class="h-16 w-12 shrink-0 bg-neutral-200" />
          <div class="min-w-0">
          <div class="font-medium">{{ txServer(c.display_name) }}</div>
          <div class="text-[11px] text-neutral-500">{{ tx("已启用 {0} 张参考图", [c.enabled_count]) }}</div>
          </div>
        </button>
      </aside>

      <section v-if="isNew || active" class="lg:col-span-9 space-y-4">
        <!-- 角色信息 -->
        <div class="bg-white border border-neutral-200 rounded-xl p-4 space-y-3" data-testid="character-form">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <h2 class="font-serif text-base text-neutral-900">{{ isNew ? tx("新建角色") : active?.builtin ? form.display_name : active?.display_name }}</h2>
            <div v-if="active" class="flex gap-2 text-xs">
              <button
                type="button"
                :disabled="busy !== ''"
                data-testid="copy-character"
                class="px-3 py-1.5 rounded-lg bg-neutral-100 hover:bg-neutral-200 text-neutral-900 border border-neutral-200 disabled:opacity-50"
                @click="duplicate(active.key)"
              >
                {{ active.builtin ? tx("复制后编辑") : tx("复制") }}
              </button>
              <button
                v-if="!active.builtin"
                type="button"
                :disabled="busy !== ''"
                class="px-3 py-1.5 rounded-lg bg-white hover:bg-rose-50 text-rose-700 border border-rose-200 disabled:opacity-50"
                @click="remove(active)"
              >
                {{ tx("删除") }}
              </button>
            </div>
          </div>
          <p v-if="active?.builtin" class="text-xs text-neutral-500">{{ tx("示例角色不能直接修改。点「复制后编辑」得到一份你自己的角色。") }}</p>

          <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div class="space-y-1">
              <label class="block text-xs font-medium text-neutral-700" for="char-name">{{ tx("角色名 *") }}</label>
              <input id="char-name" v-model="form.display_name" :disabled="!editable" maxlength="32" :class="inputCls" data-testid="char-name" :placeholder="tx('例如：小满')" />
            </div>
            <div class="space-y-1">
              <span class="block text-xs font-medium text-neutral-700">{{ tx("角色类型") }}</span>
              <div class="flex gap-4 text-sm pt-1.5">
                <label v-for="k in lib.kinds" :key="k.value" class="flex items-center gap-1.5">
                  <input v-model="form.kind" type="radio" :value="k.value" :disabled="!editable" :data-testid="`kind-${k.value}`" />
                  {{ txServer(k.label) }}
                </label>
              </div>
            </div>
          </div>
          <div class="space-y-1">
            <label class="block text-xs font-medium text-neutral-700" for="char-tags">{{ tx("外貌提示词 *") }}</label>
            <textarea
              id="char-tags"
              v-model="form.visual_tags"
              :disabled="!editable"
              rows="3"
              maxlength="1000"
              :class="inputCls"
              data-testid="char-tags"
              :placeholder="tx('生成画面时用来描述这个角色，建议英文。例如：young woman, short black bob hair, round glasses, mustard yellow raincoat')"
            />
          </div>
          <div class="space-y-1">
            <label class="block text-xs font-medium text-neutral-700" for="char-desc">{{ tx("简介") }}</label>
            <textarea id="char-desc" v-model="form.description" :disabled="!editable" rows="2" maxlength="500" :class="inputCls" :placeholder="tx('人设、性格、口头禅等，写分镜时会参考')" />
          </div>
          <details class="text-sm">
            <summary class="cursor-pointer text-xs text-neutral-600">{{ tx("更多设定（可选）") }}</summary>
            <div class="grid grid-cols-1 md:grid-cols-3 gap-3 pt-3">
              <input v-model="form.profile.identity.age" :disabled="!editable" :class="inputCls" :placeholder="tx('年龄')" />
              <input v-model="form.profile.identity.profession" :disabled="!editable" :class="inputCls" :placeholder="tx('职业')" />
              <input v-model="form.profile.identity.personality" :disabled="!editable" :class="inputCls" :placeholder="tx('性格')" />
              <input v-model="form.profile.appearance.hair" :disabled="!editable" :class="inputCls" :placeholder="tx('发型')" />
              <input v-model="form.profile.appearance.face" :disabled="!editable" :class="inputCls" :placeholder="tx('脸型 / 五官')" />
              <input v-model="form.profile.appearance.body" :disabled="!editable" :class="inputCls" :placeholder="tx('体型')" />
              <input v-model="form.profile.wardrobe.casual" :disabled="!editable" :class="inputCls" :placeholder="tx('日常穿搭')" />
              <input v-model="form.profile.wardrobe.formal" :disabled="!editable" :class="inputCls" :placeholder="tx('正式穿搭')" />
              <input v-model="form.propsText" :disabled="!editable" :class="inputCls" :placeholder="tx('常用道具，用顿号分隔')" />
            </div>
          </details>
          <div v-if="form.kind === 'real_person' && editable" class="rounded-lg bg-amber-50 border border-amber-200 px-3 py-2 text-xs text-amber-800 leading-relaxed">
            {{ tx("真人角色：按《互联网信息服务深度合成管理规定》，生成或编辑真人的脸、声音前，需要取得本人的单独同意。保存后请在下方上传本人签字的授权书，授权前不能用来生成。") }}
          </div>
          <div v-if="editable" class="flex justify-end">
            <button
              type="button"
              :disabled="busy !== '' || !form.display_name.trim() || !form.visual_tags.trim()"
              data-testid="save-character"
              class="px-4 py-2 rounded-lg bg-neutral-900 hover:bg-blue-700 text-white text-sm disabled:opacity-50"
              @click="save"
            >
              {{ busy === "save" ? tx("保存中...") : isNew ? tx("创建角色") : tx("保存修改") }}
            </button>
          </div>
        </div>

        <!-- 真人授权 -->
        <div v-if="active && !active.builtin && active.kind === 'real_person'" class="bg-white border border-neutral-200 rounded-xl p-4 space-y-3" data-testid="consent-panel">
          <h3 class="font-serif text-sm text-neutral-900">{{ tx("本人授权") }}</h3>
          <div v-if="active.consent" class="text-xs text-neutral-700 space-y-1">
            <div>{{ tx("✓ 已记录授权：{0}（{1}）", [active.consent.signer, active.consent.confirmed_at.slice(0, 10)]) }}</div>
            <div class="text-neutral-500">{{ tx("范围：{0} · 文件：{1}", [active.consent.scope, active.consent.filename]) }}</div>
          </div>
          <template v-else>
            <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
              <input v-model="consentForm.signer" maxlength="32" :class="inputCls" :placeholder="tx('授权人姓名')" data-testid="consent-signer" />
              <input v-model="consentForm.scope" maxlength="500" :class="inputCls" :placeholder="tx('授权范围，例如：本店抖音账号短视频，至 2027 年底')" data-testid="consent-scope" />
            </div>
            <div class="flex flex-wrap items-center gap-3 text-xs">
              <label class="px-3 py-1.5 rounded-lg bg-neutral-100 hover:bg-neutral-200 border border-neutral-200 cursor-pointer">
                {{ consentFile ? consentFile.name : tx("选择授权书（PDF / 图片）") }}
                <input type="file" accept="application/pdf,image/png,image/jpeg,image/webp" class="hidden" data-testid="consent-file" @change="onConsentFile" />
              </label>
              <label class="flex items-center gap-1.5 text-neutral-700">
                <input v-model="consentForm.confirmed" type="checkbox" data-testid="consent-confirm" />
                {{ tx("我确认已取得本人对使用其肖像生成视频的单独书面同意") }}
              </label>
            </div>
            <button
              type="button"
              :disabled="busy !== '' || !consentForm.confirmed || !consentForm.signer.trim() || !consentForm.scope.trim() || !consentFile"
              data-testid="consent-submit"
              class="px-3 py-1.5 rounded-lg bg-neutral-900 hover:bg-blue-700 text-white text-xs disabled:opacity-50"
              @click="submitConsent(active.key)"
            >
              {{ busy === "consent" ? tx("上传中...") : tx("提交授权") }}
            </button>
          </template>
        </div>

        <!-- 参考图 -->
        <div v-if="active" class="bg-white border border-neutral-200 rounded-xl p-4 space-y-3">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <h3 class="font-serif text-sm text-neutral-900">{{ tx("参考图") }}</h3>
            <span v-if="!active.db_available" class="text-[11px] text-amber-700">{{ tx("数据库不可用，仅显示 characters.yaml 中的图，暂不能上传") }}</span>
          </div>
          <p class="text-xs text-neutral-500">
            {{ tx("支持多参考图的视频模型（如可灵 4.0 Flash）会按「正面 → 3/4 侧 → 侧面 → 半身」的顺序带上启用的图；只认首帧的模型（如 Fliq）只靠首帧保持一致。") }}
          </p>
          <p v-if="!active.assets.length" class="text-xs text-neutral-400">{{ tx("还没有参考图。上传照片，或用下面的「一键生成多视角」从外貌提示词生成。") }}</p>

          <div class="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 gap-3" data-testid="asset-grid">
            <div
              v-for="a in active.assets"
              :key="a.id"
              :class="['rounded-lg border overflow-hidden bg-white', a.enabled ? 'border-neutral-200' : 'border-neutral-200 opacity-50']"
            >
              <div class="aspect-[3/4] bg-white flex items-center justify-center">
                <img v-if="a.url" :src="buildAuthorizedAssetUrl(a.url)" :alt="viewLabel(a.view, a.view_label)" class="w-full h-full object-cover" />
                <span v-else class="text-[11px] text-neutral-400 px-2 text-center">characters.yaml</span>
              </div>
              <div class="px-2 py-1.5 flex items-center justify-between gap-1 text-[11px]">
                <span class="text-neutral-700">{{ viewLabel(a.view, a.view_label) }}<span class="text-neutral-400"> · {{ a.source === "generated" ? tx("生成") : a.source === "yaml" ? tx("预置") : tx("上传") }}</span></span>
                <button
                  v-if="!active.builtin && !String(a.id).startsWith('yaml:')"
                  type="button"
                  :disabled="busy === a.id"
                  class="px-1.5 py-0.5 rounded bg-neutral-100 hover:bg-neutral-200 text-neutral-800"
                  @click="toggle(a.id, !a.enabled)"
                >
                  {{ a.enabled ? tx("停用") : tx("启用") }}
                </button>
              </div>
            </div>
          </div>

          <div v-if="active.db_available && !active.builtin" class="flex flex-wrap items-center gap-2 pt-2 border-t border-neutral-200 text-xs">
            <span class="text-neutral-500">{{ tx("上传参考图：") }}</span>
            <select v-model="uploadView[active.key]" class="rounded bg-neutral-100 border border-neutral-200 px-2 py-1 text-neutral-900">
              <option v-for="v in lib.views" :key="v.value" :value="v.value">{{ txServer(v.label) }}</option>
            </select>
            <label class="px-3 py-1 rounded-lg bg-neutral-900 hover:bg-blue-700 text-white cursor-pointer">
              {{ busy === "upload" ? tx("上传中...") : tx("选择图片") }}
              <input type="file" accept="image/png,image/jpeg,image/webp" class="hidden" data-testid="asset-upload" @change="onUpload(active.key, $event)" />
            </label>
            <span class="text-neutral-400">
              PNG / JPG / WEBP{{ tx("，≤ 15MB。") }}{{ active.kind === "real_person" ? tx("只上传已授权本人的照片") : tx("真人照片请把角色类型设为「真人」并上传授权") }}
            </span>
          </div>
        </div>

        <!-- 多视角生成 -->
        <div v-if="active && active.db_available && canGenerate" data-testid="turnaround-panel" class="bg-white border border-neutral-200 rounded-xl p-4 space-y-3">
          <h3 class="font-serif text-sm text-neutral-900">{{ tx("一键生成多视角（文生图，按次计费）") }}</h3>
          <p class="text-xs text-neutral-500">
            {{ active.enabled_count ? tx("以已启用的参考图为基准生成其他角度。") : tx("还没有参考图时按外貌提示词直接生成；建议先只生成「正面」，采纳后再生成其他角度，一致性更好。") }}
          </p>
          <div class="flex flex-wrap gap-1.5 text-xs">
            <button
              v-for="v in lib.views"
              :key="v.value"
              type="button"
              :class="[
                'px-2.5 py-1 rounded-sm border',
                (turnaroundViews[active.key] || []).includes(v.value)
                  ? 'bg-blue-700/25 border-blue-700 text-blue-700'
                  : 'bg-white border-neutral-200 text-neutral-700',
              ]"
              @click="toggleView(active.key, v.value)"
            >
              {{ txServer(v.label) }}
            </button>
          </div>
          <div class="flex flex-wrap items-center gap-2 text-xs">
            <button
              type="button"
              :disabled="busy !== '' || !(turnaroundViews[active.key] || []).length"
              class="px-3 py-1.5 rounded-lg bg-neutral-100 hover:bg-neutral-200 text-neutral-900 border border-neutral-200 disabled:opacity-50"
              @click="askQuote(active.key)"
            >
              {{ tx("先看报价") }}
            </button>
            <template v-if="quote[active.key] != null">
              <span class="text-neutral-700" data-testid="turnaround-quote">{{ tx("将生成 {0} 张，预计 ¥{1}", [(turnaroundViews[active.key] || []).length, quote[active.key]!.toFixed(2)]) }}</span>
              <button
                type="button"
                :disabled="busy !== ''"
                class="px-3 py-1.5 rounded-lg bg-neutral-900 hover:bg-blue-700 text-white disabled:opacity-50"
                @click="confirmTurnaround(active.key)"
              >
                {{ busy === "turnaround" ? tx("生成中（约 1 分钟）...") : tx("确认生成") }}
              </button>
            </template>
          </div>
          <div v-if="(candidates[active.key] || []).length" class="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 gap-3">
            <div v-for="c in candidates[active.key]" :key="c.candidate || c.view" class="rounded-lg border border-neutral-200 bg-white overflow-hidden">
              <div class="aspect-[3/4] bg-white flex items-center justify-center">
                <img v-if="c.url" :src="buildAuthorizedAssetUrl(c.url)" :alt="viewLabel(c.view)" class="w-full h-full object-cover" />
                <span v-else class="text-[11px] text-rose-700 px-2 text-center">{{ tx("生成失败：{0}", [txServer(c.error ?? "")]) }}</span>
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
                  {{ tx("采纳") }}
                </button>
              </div>
            </div>
          </div>
        </div>
      </section>
    </div>
  </div>
</template>
