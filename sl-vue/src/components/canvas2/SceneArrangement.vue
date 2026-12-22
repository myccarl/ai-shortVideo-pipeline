<script setup lang="ts">
import { ref } from "vue";
import SceneJobs from "./SceneJobs.vue";
import client from "@/api/client";
import { extractApiError } from "@/api/webApi";

interface Scene {
  id: string;
  name: string;
  members: string[];
  merge_hint?: { suggested: boolean; reasons: string[]; similarity: number };
}
interface Arrangement {
  branch_id: string;
  revision: number;
  name: string;
  can_undo: boolean;
  scenes: Scene[];
  shots: Record<string, { clip_no: number; seconds: number; visual: string; selected: string }>;
  errors: { code: string; shot_id?: string; scene_id?: string }[];
  planned: Record<string, string[]>;
}

const props = defineProps<{ projectId: string; renderEnabled?: boolean }>();
const base = `/api/v1/web/projects/${props.projectId}/branches`;
const dialog = ref<HTMLDialogElement>();
const data = ref<Arrangement>();
const busy = ref(false);
const message = ref("");
const canImport = ref(false);
const confirmId = ref("");
const errorLabels: Record<string, string> = {
  missing_video: "镜头视频不可用", missing_frame: "首帧不可用", deleted_subject: "商品引用失效",
  missing_version: "缺少镜头版本", missing_final: "成片不可用", dangling_input: "历史接续来源缺失",
};

async function run(operation: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true;
  confirmId.value = message.value = "";
  try {
    await operation();
  } catch (err) {
    message.value = extractApiError(err);
  } finally {
    busy.value = false;
  }
}

function open() {
  dialog.value?.showModal();
  run(async () => {
    data.value = undefined;
    canImport.value = false;
    const { data: index } = await client.get(base);
    const branch = index.branches.find((b: { baseline: boolean }) => b.baseline);
    if (branch) data.value = (await client.get(`${base}/${branch.id}/graph`)).data;
    else if (index.has_snapshot) canImport.value = true;
    else message.value = "缺少逐镜快照，仅支持原项目预览。";
  });
}

function save(action: string, params: Record<string, unknown> = {}) {
  run(async () => {
    const current = data.value;
    const url = current ? `${base}/${current.branch_id}/commands` : base;
    const body = current ? { revision: current.revision, action, ...params } : {};
    data.value = (await client.post(url, { ...body, request_id: crypto.randomUUID() }, { timeout: 90000 })).data;
  });
}

function moveUp(index: number) {
  const order = data.value!.scenes.map(s => s.id);
  [order[index - 1], order[index]] = [order[index], order[index - 1]];
  save("reorder", { order });
}

function merge(s: Scene, index: number) {
  if (!s.merge_hint?.suggested && confirmId.value !== s.id) {
    confirmId.value = s.id;
    return;
  }
  save("merge", { scene_id: s.id, source_id: data.value!.scenes[index + 1].id, confirm: confirmId.value === s.id });
}

function rename(s: Scene, event: Event) {
  const input = event.target as HTMLInputElement;
  const name = input.value.trim();
  input.value = s.name;
  if (name && name !== s.name) save("rename", { scene_id: s.id, name });
}
</script>

<template>
  <button type="button" class="rounded-full border px-3 py-1.5" @click="open">场景编排</button>
  <dialog ref="dialog" aria-label="场景编排" class="m-auto max-h-[85vh] w-[min(94vw,600px)] rounded-2xl p-5 text-sm text-neutral-800 backdrop:bg-black/30 whitespace-normal">
    <header class="flex items-center justify-between gap-3">
      <h2 class="font-semibold text-lg">场景编排</h2>
      <button class="px-2 py-1" @click="dialog?.close()">关闭</button>
    </header>
    <p class="my-2 text-neutral-500">单独保存编排，原项目和成片不变。<span v-if="!renderEnabled">此处不生成视频，不扣费。</span></p>
    <p v-if="message" role="alert" class="text-amber-800">{{ message }}</p>
    <p v-if="busy" role="status">正在核对镜头与素材…</p>
    <fieldset :disabled="busy" class="space-y-3">
      <button v-if="!data && canImport" class="rounded-lg bg-blue-700 px-3 py-2 text-white" @click="save('baseline')">从当前项目建立基线</button>
      <template v-if="data">
        <SceneJobs v-if="renderEnabled" :key="data.branch_id + ':' + data.revision" :project-id="projectId"
          :branch-id="data.branch_id" :revision="data.revision" :scenes="data.scenes" @selected="open" />
        <div class="flex items-center justify-between">
          <span>{{ data.name }} · 修订 {{ data.revision }} · {{ data.scenes.length }} 场</span>
          <button :disabled="!data.can_undo" class="text-blue-700 disabled:text-neutral-400" @click="save('undo')">撤销上一步</button>
        </div>
        <p v-if="data.errors.length" role="alert" class="text-amber-800">
          {{ data.errors.map(e => errorLabels[e.code] ?? e.code).join("、") }}，请核对原始素材。
        </p>
        <p v-else-if="Object.keys(data.planned).length" class="text-amber-800">预计更新 {{ Object.keys(data.planned).length }} 项，尚未执行。</p>
        <section v-for="(s, i) in data.scenes" :key="s.id" class="rounded-xl border p-3">
          <div class="flex items-center gap-2">
            <input :value="s.name" :aria-label="'第 ' + (i + 1) + ' 场名称'" maxlength="80" class="w-1/2 rounded border px-2 py-1 font-semibold" @change="rename(s, $event)" />
            <span>{{ s.members.reduce((a, k) => a + data!.shots[k].seconds, 0) }} 秒</span>
            <button v-if="i" class="ml-auto text-blue-700" @click="moveUp(i)">上移</button>
          </div>
          <div v-for="(k, j) in s.members" :key="k" class="mt-2">
            <button v-if="j" class="text-blue-700" @click="save('split', {scene_id: s.id, shot_id: k})">从此镜拆场</button>
            <p class="break-words">镜头 {{ data.shots[k].clip_no }} · {{ data.shots[k].visual }}</p>
          </div>
          <div v-if="s.merge_hint" class="mt-3 text-xs">
            <span v-if="s.merge_hint.suggested" class="mr-2 text-neutral-500">场景线索相符，建议合并</span>
            <span v-if="confirmId === s.id" class="mr-2 text-amber-800">{{ s.merge_hint.reasons.join("、") }}，请确认。</span>
            <button class="text-blue-700" @click="merge(s, i)">{{ confirmId === s.id ? "确认合并" : "合并下一场" }}</button>
          </div>
        </section>
      </template>
    </fieldset>
  </dialog>
</template>
