<script setup lang="ts">
import { tx, txServer } from "@/i18n";
import { formatTime } from "@/utils/time";
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import client from "@/api/client";
import { buildAuthorizedAssetUrl, extractApiError } from "@/api/webApi";
import type { WebProjectDetail, WebProjectEvent } from "@/types/web";
import SceneBoard from "./SceneBoard.vue";
import SceneCompare from "./SceneCompare.vue";
import ExperimentPreview from "./ExperimentPreview.vue";
import type { PendingExperimentConfirm } from "./experimentPending";
import SceneJobs from "./SceneJobs.vue";
import {
  acceptEvent,
  demoSnapshot,
  modes,
  type Audit,
  type Branch,
  type Mode,
  type Snapshot,
  type Source,
} from "./sceneStudio";

const props = defineProps<{
  project: WebProjectDetail;
  demo: boolean;
  initialBranch?: string;
  event?: WebProjectEvent;
  connection?: string;
}>();
const emit = defineEmits<{ close: [] }>();
const pid = props.project.id;
const root = "/api/v1/web/projects/" + encodeURIComponent(pid);
const url = (id: string) => root + "/branches/" + id;
const sessionKey = "scene-studio:" + pid;
const dialog = ref<HTMLDialogElement>();
const board = ref<InstanceType<typeof SceneBoard>>();
const jobs = ref<InstanceType<typeof SceneJobs>>();
const doc = ref<Snapshot>();
const branches = ref<Branch[]>([]);
const history = ref<Audit[]>([]);
const branch = computed(() => branches.value.find((b) => b.id === doc.value?.branch_id));
const working = ref(false),
  error = ref(""),
  running = ref(false);
const sid = ref(""),
  kid = ref("");
const sceneName = ref("");
const sceneIndex = computed(() => doc.value?.scenes.findIndex((s) => s.id === sid.value) ?? -1);
const following = computed(() => doc.value?.scenes[sceneIndex.value + 1]);
function moveUp() {
  const order = doc.value!.scenes.map((s) => s.id),
    i = sceneIndex.value;
  [order[i - 1], order[i]] = [order[i], order[i - 1]];
  save({ action: "reorder", order });
}
const scene = computed(() => doc.value?.scenes.find((s) => s.id === sid.value));
const item = computed(() => doc.value?.shots[kid.value]);
const locked = computed(
  () => props.demo || working.value || running.value || !!doc.value?.busy || !!doc.value?.archived,
);
type Panel = "edit" | "add" | "branches" | "jobs" | "impact" | "fork" | "";
const panel = ref<Panel>("branches");
const comparing = ref(false);
const experimenting = ref(false);
const pendingExperimentConfirms = new Map<string, PendingExperimentConfirm>();
const initialMode = ref<Mode>();
const name = ref(""),
  visual = ref(""),
  narration = ref(""),
  seconds = ref(4);
const sourceBranch = ref(""),
  frozen = ref<Snapshot>(),
  take = ref("");
const forkRevision = ref(1);
const seen = new Map<string, number>();
const managed: Record<string, string> = {
  switch: tx("切换"),
  rename: tx("命名"),
  archive: tx("归档"),
  restore: tx("恢复"),
  choose: tx("设为当前"),
};
const previous = ref(""),
  impact = ref<string[]>([]);
const pending = ref<Record<string, unknown>>();
const description = ref("");
const hasSnapshot = ref(false);
let stopped = false,
  epoch = 0;
let timer: ReturnType<typeof setTimeout> | undefined;
function remember(id: string) {
  try {
    sessionStorage.setItem(sessionKey, id);
  } catch {
    /* private browsing */
  }
}
function last() {
  try {
    return sessionStorage.getItem(sessionKey);
  } catch {
    return null;
  }
}
async function run(fn: () => Promise<void>) {
  if (working.value || props.demo || stopped) return;
  error.value = "";
  working.value = true;
  try {
    await fn();
  } catch (e) {
    error.value = extractApiError(e);
  } finally {
    working.value = false;
  }
}
async function load(id?: string, keep = false) {
  const stamp = ++epoch;
  const { data: index } = await client.get(root + "/studio");
  if (stopped || stamp !== epoch) return;
  branches.value = index.branches;
  history.value = index.history;
  const list = branches.value;
  const preferred = id || props.initialBranch || last();
  const b =
    list.find((b) => b.id === preferred && !b.archived) ||
    list.find((b) => b.chosen) ||
    list.find((b) => b.baseline);
  if (!b) {
    hasSnapshot.value = (await client.get(root + "/branches")).data.has_snapshot;
    return;
  }
  const { data } = await client.get(url(b.id) + "/studio");
  if (stopped || stamp !== epoch) return;
  const changed = doc.value?.branch_id !== b.id || doc.value?.revision !== data.revision;
  if (changed) {
    pending.value = undefined;
    frozen.value = undefined;
    sourceBranch.value = "";
    running.value = false;
    name.value = txServer(b.name);
    if (doc.value && keep) error.value = tx("分支已更新，已读取最新修订，请重新确认编辑。");
    panel.value = doc.value ? "" : "branches";
    sid.value = data.scenes[0]?.id || "";
    kid.value = data.scenes[0]?.members[0] || "";
  }
  doc.value = data;
  running.value = data.busy;
  remember(b.id);
  clearTimeout(timer);
  if (data.busy) timer = setTimeout(refresh, 2000);
}
function refresh() {
  if (working.value) {
    clearTimeout(timer);
    timer = setTimeout(refresh, 900);
    return;
  }
  run(() => load(doc.value?.branch_id, true));
}
function onBusy(value: boolean) {
  running.value = value;
  if (value) {
    clearTimeout(timer);
    timer = setTimeout(refresh, 2000);
  } else if (doc.value?.busy) refresh();
}
function updateStatus() {
  jobs.value?.reload();
  refresh();
}
watch(
  () => props.event,
  (e) => {
    if (!doc.value || props.demo || !acceptEvent(e, pid, doc.value, seen)) return;
    if (e?.payload.status === "running") {
      running.value = true;
      return;
    }
    running.value = false;
    updateStatus();
  },
);
watch(
  () => props.connection,
  (value, old) => {
    if (value === "open" && old) updateStatus();
  },
);
onMounted(() => {
  dialog.value?.showModal?.();
  if (props.demo) {
    doc.value = demoSnapshot(props.project);
    panel.value = "";
    return;
  }
  window.addEventListener("focus", refresh);
  run(() => load());
});
onBeforeUnmount(() => {
  stopped = true;
  epoch++;
  clearTimeout(timer);
  window.removeEventListener("focus", refresh);
});

function baseline() {
  run(async () => {
    const { data } = await client.post(root + "/branches", { request_id: crypto.randomUUID() });
    await load(data.branch_id);
  });
}
function openScene(id: string, k: string) {
  sid.value = id;
  kid.value = k;
  sceneName.value = txServer(scene.value?.name || "");
  visual.value = item.value?.visual || "";
  narration.value = item.value?.narration || "";
  frozen.value = undefined;
  sourceBranch.value = "";
  panel.value = "edit";
}
function add(id: string) {
  sid.value = id;
  visual.value = "";
  seconds.value = 4;
  panel.value = "add";
}
function fork() {
  name.value = "";
  forkRevision.value = doc.value!.revision;
  panel.value = "fork";
}
function create() {
  const d = doc.value!;
  run(async () => {
    const { data } = await client.post(root + "/branches", {
      parent_id: d.branch_id,
      revision: forkRevision.value,
      request_id: crypto.randomUUID(),
      name: name.value.trim(),
    });
    await load(data.branch_id);
    panel.value = "branches";
  });
}
function lifecycle(b: Branch, action: string) {
  run(async () => {
    await client.post(url(b.id) + "/lifecycle", {
      action,
      request_id: crypto.randomUUID(),
      revision: b.head,
      meta_version: b.meta_version,
      ...(action === "rename" ? { name: name.value.trim() } : {}),
    });
    await load(action === "switch" ? b.id : doc.value?.branch_id);
    panel.value = "branches";
    name.value = txServer(branch.value?.name || "");
  });
}
function describe(key: string) {
  const d = doc.value!;
  if (key === "final") return tx("成片");
  const id = key.split(":")[1];
  return d.shots[id] ? tx("镜 ") + d.shots[id].clip_no : txServer(d.scenes.find((s) => s.id === id)?.name || "") || tx("新增镜头");
}
function preview(change: Record<string, unknown>, label: string) {
  if (locked.value) return;
  const d = doc.value!;
  const body = { ...change, revision: d.revision, request_id: crypto.randomUUID() };
  run(async () => {
    const { data } = await client.post(url(d.branch_id) + "/studio/preview", body);
    const prior = data.previous;
    previous.value = prior.frame
      ? tx("首帧 ") + prior.frame.slice(0, 5)
      : prior.shot
        ? describe("shot:" + prior.shot) + tx(" 尾帧")
        : prior.products
          ? tx("商品 ") + (prior.products.join(tx("、")) || tx("无"))
          : prior.version
            ? "v" + prior.version
            : prior.included !== undefined
              ? prior.included
                ? tx("已连至成片")
                : tx("未入片")
              : tx("无");
    impact.value = data.affected.map(describe);
    pending.value = { ...body, preview_hash: data.preview_hash };
    description.value = label;
    panel.value = "impact";
  });
}
function wire(s: Source, target: string) {
  preview(
    { action: "connect", port: s.port, source: s.source, target },
    s.label + " → " + (target === "final" ? tx("成片") : describe("shot:" + target)),
  );
}
function detach(port: string, source: string, target: string, label: string) {
  preview({ action: "disconnect", port, source, target }, tx("断开") + label);
}
function detachSource() {
  const d = doc.value!,
    src = item.value!.source;
  const parent = d.scenes.find((s) => s.members.includes(src.shot || ""));
  if (src.frame) detach("frame", src.frame, kid.value, tx("首帧"));
  else if (parent?.whole) detach("scene_tail", parent.id, kid.value, tx("场尾"));
  else if (src.shot) detach("tail", src.shot, kid.value, tx("尾帧"));
}
function save(data?: Record<string, unknown>) {
  if (locked.value) return;
  const d = doc.value!;
  const change = data ? { ...data, revision: d.revision, request_id: crypto.randomUUID() } : pending.value;
  run(async () => {
    await client.post(url(d.branch_id) + (data ? "/commands" : "/studio"), change);
    await load(d.branch_id);
    panel.value = "";
  });
}
function inspectBranch() {
  run(async () => {
    frozen.value = undefined;
    take.value = "";
    const b = branches.value.find((b) => b.id === sourceBranch.value);
    if (b) frozen.value = (await client.get(url(b.id) + "/graph?revision=" + b.head)).data;
  });
}
function showJobs(mode?: Mode) {
  initialMode.value = mode;
  panel.value = "jobs";
}
function keydown(e: KeyboardEvent) {
  if (e.key === "Escape") {
    e.preventDefault();
    board.value?.clear();
    if (panel.value) panel.value = "";
    else emit("close");
    return;
  }
  if (
    !doc.value ||
    e.altKey ||
    e.ctrlKey ||
    e.metaKey ||
    (e.target as Element)?.closest?.("input,textarea,select,button")
  )
    return;
  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    e.preventDefault();
    const scenes = doc.value.scenes;
    const i = scenes.findIndex((s) => s.id === sid.value);
    const s = scenes[Math.max(0, Math.min(scenes.length - 1, i + (e.key === "ArrowUp" ? -1 : 1)))];
    if (s) {
      sid.value = s.id;
      panel.value = "";
      void nextTick(() => board.value?.focus(s.id));
    }
  }
}
</script>

<template>
  <dialog ref="dialog" class="studio" :aria-label="tx('创作模式')" @keydown="keydown" @cancel.prevent>
    <div class="studio-shell">
      <header class="bar">
        <button class="outline" @click="emit('close')">{{ tx("← 普通模式") }}</button>
        <strong class="font-serif !text-lg !font-normal">{{ tx("创作模式") }}</strong>
        <span v-if="demo">{{ tx("只读演示") }}</span>
        <template v-else>
          <button
            class="outline"
            @click="
              panel = 'branches';
              name = txServer(branch?.name || '');
            "
          >
            {{ tx("{0} · 分支", [txServer(branch?.name || '') || tx("分支")]) }}
          </button>
          <span v-if="doc">{{ tx("修订 {0}", [doc.revision]) }}</span>
          <span v-if="branch?.chosen" class="badge">{{ tx("当前方案") }}</span>
          <span v-if="doc?.busy || running" role="status">{{ tx("生成中 · 编辑已锁定") }}</span>
          <button v-if="doc" :disabled="locked || !doc.can_undo" @click="save({ action: 'undo' })">{{ tx("撤销") }}</button>
          <button v-if="doc && branches.length" class="outline" data-testid="studio-compare-btn" @click="comparing = true">
            {{ tx("并排对比") }}
          </button>
          <button
            v-if="doc && branches.length && project.experiments_enabled && !demo"
            class="outline"
            data-testid="studio-experiment-btn"
            @click="experimenting = true"
          >
            {{ tx("发布实验") }}
          </button>
          <button @click="refresh">{{ tx("刷新") }}</button>
          <button v-if="doc && project.scene_render_enabled" class="primary" @click="showJobs()">
            {{ tx("报价与订单") }}
          </button>
        </template>
      </header>
      <div v-if="error" role="alert" class="alert">{{ error }} <button @click="error = ''">{{ tx("知道了") }}</button></div>
      <div v-if="!doc" class="empty">
        <p v-if="working">{{ tx("正在读取编排…") }}</p>
        <div v-else-if="hasSnapshot" class="satin-navy !mx-auto !mt-[8vh] !block w-full max-w-3xl !px-8 !py-24 text-center">
          <h2 class="font-serif text-[34px] leading-tight tracking-[0.06em] text-white">{{ tx("把这支片子拆开重新创作") }}</h2>
          <p class="mx-auto mb-8 mt-4 max-w-md text-sm leading-6 text-slate-300">{{ tx("先把现有镜头存成一份基线，再在它的分支上改分镜、换素材、比较版本。原项目不受影响。") }}</p>
          <button class="!inline-block !w-auto !border !border-gold-300 !bg-transparent !px-8 !py-3 !text-white hover:!bg-white hover:!text-neutral-900" @click="baseline">{{ tx("从当前项目建立基线") }}</button>
        </div>
        <p v-else>{{ tx("缺少逐镜快照，可返回普通模式查看原成片。") }}</p>
      </div>
      <main v-else>
        <SceneBoard
          ref="board"
          :key="doc.branch_id"
          :pid="pid"
          :products="project.subjects ?? []"
          :doc="doc"
          :demo="demo"
          :locked="locked"
          :selected="sid"
          @open="openScene"
          @connect="wire"
          @add="add"
        />
        <aside v-if="panel" :class="{ wide: panel === 'jobs' }">
          <div class="pane-title">
            <strong>{{
              {
                branches: tx("方案分支"),
                fork: tx("新建分支"),
                add: tx("派生"),
                edit: tx("场景与镜头"),
                jobs: tx("报价与订单"),
                impact: tx("确认变更"),
              }[panel]
            }}</strong>
            <button @click="panel = ''">{{ tx("收起") }}</button>
          </div>
          <section v-if="panel === 'branches' && branch">
            <button class="primary" :disabled="working" @click="fork">{{ tx("＋ 新建分支") }}</button>
            <div v-for="b in branches" :key="b.id" class="branch" :class="{ active: b.id === doc.branch_id }">
              <b>{{ txServer(b.name) }}</b> {{ tx("· 修订 {0}", [b.head]) }}
              <small>{{
                b.baseline
                  ? tx("基线")
                  : tx("派生自 ") +
                    (txServer(branches.find((x) => x.id === b.parent_id)?.name || '') || tx("历史分支")) +
                    tx(" · 修订 ") +
                    b.parent_revision
              }}</small>
              <span v-if="b.chosen" class="badge">{{ tx("当前方案") }}</span>
              <div v-if="b.archived">
                {{ tx("已归档") }} <button :disabled="working" @click="lifecycle(b, 'restore')">{{ tx("恢复") }}</button>
              </div>
              <div v-else class="row">
                <button v-if="b.id !== doc.branch_id" :disabled="working" @click="lifecycle(b, 'switch')">
                  {{ tx("切换到 {0}", [txServer(b.name)]) }}
                </button>
                <span v-else>{{ tx("正在浏览") }}</span>
                <button
                  v-if="!b.chosen || b.chosen_revision !== b.head"
                  :disabled="working || (b.id === doc.branch_id && locked)"
                  @click="lifecycle(b, 'choose')"
                >
                  {{ b.chosen ? tx("采用此修订") : tx("设为当前方案") }}
                </button>
                <button
                  v-if="!b.baseline && !b.chosen"
                  :disabled="working || (b.id === doc.branch_id && locked)"
                  @click="lifecycle(b, 'archive')"
                >
                  {{ tx("归档") }}
                </button>
              </div>
            </div>
            <label>{{ tx("正在浏览的分支名称") }}<input v-model="name" maxlength="80" /></label>
            <button
              :disabled="working || !name.trim() || name.trim() === txServer(branch.name)"
              @click="lifecycle(branch, 'rename')"
            >
              {{ tx("保存分支名") }}
            </button>
            <small
              >{{ tx("切换只影响本标签页。设为当前方案会更新默认分支，并将该修订的有效成片提供给工作台只读播放。普通模式成片保持不变。") }}</small
            >
            <details v-if="history.length">
              <summary>{{ tx("最近操作") }}</summary>
              <p v-for="(e, i) in history" :key="i">
                {{ tx("{0} · {1} {2} · 修订 {3}", [managed[e.action], txServer(e.details.name || ''), txServer(e.details.new_name || ''), e.revision]) }}<small>{{ e.actor }} · {{ formatTime(e.created_at, { includeDate: true }) }}</small>
              </p>
            </details>
          </section>
          <section v-if="panel === 'fork'">
            <p>{{ tx("从 {0} 的固定修订复用素材，之后独立编辑。", [txServer(branch?.name || '')]) }}</p>
            <label
              >{{ tx("来源修订") }}<input v-model.number="forkRevision" type="number" min="1" :max="doc.revision"
            /></label>
            <label
              >{{ tx("新分支名称") }}<input v-model="name" maxlength="80" @keydown.enter.prevent="name.trim() && create()"
            /></label>
            <button
              class="primary"
              :disabled="!name.trim() || working || forkRevision < 1 || forkRevision > doc.revision"
              @click="create"
            >
              {{ tx("创建并打开") }}
            </button>
          </section>
          <section v-if="panel === 'impact'">
            <strong>{{ description }}</strong>
            <p>{{ tx("原关系 · {0}", [previous]) }}</p>
            <p>{{ tx("影响范围 · {0}", [impact.join(tx("、")) || tx("仅保存方案")]) }}</p>
            <p>{{ tx("新增费用 ¥0.00 · 不发起生成") }}</p>
            <div class="row">
              <button class="primary" :disabled="locked" @click="save()">{{ tx("确认变更") }}</button>
              <button @click="panel = ''">{{ tx("取消") }}</button>
            </div>
          </section>
          <section v-if="panel === 'add' && scene && !demo">
            <b>{{ txServer(scene.name) }}</b>
            <button @click="fork">{{ tx("从此修订新建分支") }}</button>
            <template v-for="(cost, mode) in doc.prices[sid]" :key="mode">
              <button
                v-if="cost != null && !scene.variants?.includes(mode)"
                :disabled="locked"
                @click="preview({ action: 'variant', mode, target: sid }, tx('添加') + modes[mode] + tx('方案'))"
              >
                {{ tx("添加{0}方案 · 预计 ¥{1}", [modes[mode], cost.toFixed(2)]) }}
              </button>
            </template>
            <small>{{ tx("添加方案只保存意向。执行时需要单独报价和确认。") }}</small>
            <label>{{ tx("后续镜头画面") }}<textarea v-model="visual" maxlength="512" :placeholder="tx('描述下一个镜头')" /></label>
            <label>{{ tx("时长（3–15 秒）") }}<input v-model.number="seconds" type="number" min="3" max="15" /></label>
            <button
              class="primary"
              :disabled="locked || !visual.trim() || !Number.isInteger(seconds) || seconds < 3 || seconds > 15"
              @click="
                preview({ action: 'append', visual, seconds, target: sid }, tx('新增后续镜头，独立成场，暂不入片'))
              "
            >
              {{ tx("创建后续镜头") }}
            </button>
          </section>
          <section v-if="panel === 'edit' && item && scene">
            <strong>{{ tx("{0} · 镜 {1}", [txServer(scene.name), item.clip_no]) }}</strong>
            <label>{{ tx("画面") }}<textarea v-model="visual" maxlength="2500" :disabled="locked" /></label>
            <label>{{ tx("旁白") }}<textarea v-model="narration" maxlength="5000" :disabled="locked" /></label>
            <template v-if="!demo">
              <button
                class="primary"
                :disabled="locked || !visual.trim() || (visual === item.visual && narration === item.narration)"
                @click="save({ action: 'edit', shot_id: kid, visual, narration })"
              >
                {{ tx("保存镜头") }}
              </button>
              <div class="row">
                <button
                  v-if="item.source.frame || item.source.shot"
                  :disabled="locked || (!!scene.whole && kid !== scene.members[0])"
                  @click="detachSource"
                >
                  {{ tx("断开首帧输入") }}
                </button>
                <button
                  v-for="id in item.refs"
                  :key="id"
                  :disabled="locked"
                  @click="detach('product', id, kid, tx('商品 ') + id)"
                >
                  {{ tx("断开商品 {0}", [project.subjects?.find((p) => p.id === id)?.title || id]) }}
                </button>
                <button
                  v-if="scene.included !== false && doc.scenes.filter((s) => s.included !== false).length > 1"
                  :disabled="locked"
                  @click="detach('output', sid, 'final', tx('成片输入'))"
                >
                  {{ tx("移出成片") }}
                </button>
              </div>
              <details>
                <summary>{{ tx("编排此分支") }}</summary>
                <label>{{ tx("场景名称") }}<input v-model="sceneName" maxlength="80" :disabled="locked" /></label>
                <button
                  :disabled="locked || !sceneName.trim() || sceneName.trim() === txServer(scene.name)"
                  @click="save({ action: 'rename', scene_id: sid, name: sceneName.trim() })"
                >
                  {{ tx("修改场景名") }}
                </button>
                <button v-if="sceneIndex > 0" :disabled="locked" @click="moveUp">{{ tx("上移一场") }}</button>
                <button
                  v-if="scene.members[0] !== kid"
                  :disabled="locked"
                  @click="save({ action: 'split', scene_id: sid, shot_id: kid })"
                >
                  {{ tx("从此镜拆场") }}
                </button>
                <template v-if="following && (scene.included !== false) === (following.included !== false)">
                  <small
                    >{{ tx("合并后使用逐镜版本，原整场视频保留在历史中。{0}", [scene.merge_hint?.reasons.map(txServer).join(tx("、"))]) }}</small
                  >
                  <button
                    :disabled="locked"
                    @click="save({ action: 'merge', scene_id: sid, source_id: following.id, confirm: true })"
                  >
                    {{ tx("确认合并下一场") }}
                  </button>
                </template>
              </details>
              <template v-if="!scene.whole">
                <b>{{ tx("镜头版本") }}</b>
                <div v-for="(t, v) in item.takes" :key="v" class="row">
                  <a
                    v-if="t.media"
                    :href="buildAuthorizedAssetUrl('/api/v1/web/assets/' + t.media.asset_id)"
                    target="_blank"
                    rel="noopener"
                    >{{ tx("预览 v{0}", [v]) }}</a
                  >
                  <span v-if="t.frozen_from">{{ tx("冻结版本") }}</span>
                  <button
                    v-if="v !== item.selected"
                    :disabled="locked"
                    @click="preview({ action: 'version', target: kid, version: Number(v) }, tx('选用 v') + v)"
                  >
                    {{ tx("免费切换") }}
                  </button>
                  <span v-else>{{ tx("已选") }}</span>
                </div>
                <label v-if="branches.some((b) => !b.archived && b.id !== doc?.branch_id)"
                  >{{ tx("从其他分支冻结此镜头") }}
                  <select v-model="sourceBranch" :disabled="locked" @change="inspectBranch">
                    <option value="">{{ tx("选择分支") }}</option>
                    <option
                      v-for="b in branches.filter((b) => !b.archived && b.id !== doc?.branch_id)"
                      :key="b.id"
                      :value="b.id"
                    >
                      {{ tx("{0} · 修订 {1}", [txServer(b.name), b.head]) }}
                    </option>
                  </select>
                </label>
                <div v-if="frozen">
                  <select v-model="take" :aria-label="tx('冻结版本')">
                    <option value="">{{ tx("选择版本") }}</option>
                    <option v-for="(_, v) in frozen.shots[kid]?.takes || {}" :key="v" :value="v">v{{ v }}</option>
                  </select>
                  <button
                    :disabled="locked || !take"
                    @click="
                      preview(
                        {
                          action: 'freeze',
                          source: sourceBranch,
                          source_revision: frozen.revision,
                          version: Number(take),
                          target: kid,
                        },
                        tx('冻结修订 ') + frozen.revision + tx(' 的 v') + take,
                      )
                    "
                  >
                    {{ tx("冻结并选用") }}
                  </button>
                </div>
              </template>
              <a
                v-else
                :href="buildAuthorizedAssetUrl('/api/v1/web/assets/' + scene.whole.assets[0].asset_id)"
                target="_blank"
                rel="noopener"
                >{{ tx("预览整场") }}</a
              >
              <template v-if="project.scene_render_enabled">
                <button v-for="m in scene.variants" :key="m" @click="showJobs(m)">{{ tx("{0}方案报价", [modes[m]]) }}</button>
                <button @click="showJobs()">{{ tx("查看场景报价") }}</button>
              </template>
            </template>
          </section>
          <SceneJobs
            v-if="panel === 'jobs' && project.scene_render_enabled && !demo"
            ref="jobs"
            :key="doc.branch_id + ':' + doc.revision"
            :project-id="pid"
            :branch-id="doc.branch_id"
            :revision="doc.revision"
            :scenes="doc.scenes"
            :initial-scene="sid"
            :initial-mode="initialMode"
            @busy="onBusy"
            @selected="run(() => load(doc?.branch_id))"
          />
        </aside>
      </main>
    </div>
    <SceneCompare
      v-if="comparing && doc && !demo"
      :project-id="pid"
      :branches="branches"
      :scenes="doc.scenes"
      :initial-branch-id="doc.branch_id"
      :initial-scene-id="sid"
      @close="comparing = false"
      @adopted="(bid) => run(() => load(bid))"
    />
    <ExperimentPreview
      v-if="experimenting && doc && project.experiments_enabled && !demo"
      :project-id="pid"
      :branches="branches"
      :initial-branch-id="doc.branch_id"
      :demo="demo"
      :pending-confirms="pendingExperimentConfirms"
      :on-background-created="() => { if (!stopped) void run(() => load(doc?.branch_id)); }"
      @close="experimenting = false"
      @created="() => run(() => load(doc?.branch_id))"
    />
  </dialog>
</template>

<style scoped>
.studio {
  width: 100vw;
  height: 100dvh;
  max-width: none;
  max-height: none;
  border: 0;
  padding: 0;
  background: theme("colors.white");
  color: theme("colors.neutral.900");
  font-size: 14px;
}
.studio-shell {
  display: flex;
  flex-direction: column;
  height: 100%;
}
.bar,
.row,
.pane-title {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.bar,
.pane-title {
  padding: 12px 16px;
  border-bottom: 1px solid theme("colors.neutral.200");
}
.bar {
  font-size: 13px;
}
.bar strong {
  font-size: 16px;
  margin-right: auto;
}
main {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  flex: 1;
  min-height: 0;
}
aside {
  width: min(340px, 40vw);
  overflow: auto;
  border-left: 1px solid theme("colors.neutral.200");
  background: theme("colors.white");
}
aside.wide {
  width: min(570px, 54vw);
}
.pane-title {
  position: sticky;
  top: 0;
  background: theme("colors.white");
  z-index: 2;
  justify-content: space-between;
}
section,
.branch {
  display: grid;
  gap: 14px;
  padding: 16px;
  overflow-wrap: anywhere;
}
.branch {
  border: 1px solid theme("colors.neutral.200");
  border-radius: 2px;
  gap: 6px;
  padding: 12px;
}
.active {
  background: theme("colors.blue.50");
  border-color: theme("colors.blue.300");
}
button,
a {
  color: theme("colors.blue.700");
  padding: 5px 3px;
  text-align: left;
}
button:disabled {
  opacity: 0.5;
}
button.primary,
button.outline {
  border-radius: 2px;
  padding: 7px 12px;
  text-align: center;
}
/* 类名和 Tailwind 的 outline 工具类撞名，会多出一圈粗框 */
button.outline:not(:focus-visible) {
  outline: none;
}
button.outline {
  border: 1px solid theme("colors.neutral.200");
  color: theme("colors.neutral.700");
}
button.primary {
  background: theme("colors.blue.700");
  color: theme("colors.white");
}
small,
label {
  display: block;
  color: theme("colors.neutral.500");
  font-size: 12px;
}
input,
textarea,
select {
  width: 100%;
  padding: 8px;
  margin-top: 5px;
  border: 1px solid theme("colors.neutral.300");
  border-radius: 2px;
  color: theme("colors.neutral.900");
  font-size: 14px;
}
textarea {
  min-height: 76px;
}
.alert,
.empty {
  padding: 12px 18px;
}
.alert {
  background: theme("colors.amber.50");
  color: theme("colors.amber.800");
}
.badge {
  background: theme("colors.emerald.100");
  color: theme("colors.emerald.700");
  border-radius: 2px;
  padding: 3px 8px;
}
summary {
  cursor: pointer;
}
details p {
  padding: 8px 0;
  border-bottom: 1px solid theme("colors.neutral.100");
}
@media (max-width: 799px) {
  .bar {
    gap: 6px;
    padding: 8px;
  }
  .bar strong {
    font-size: 14px;
  }
  main {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: minmax(0, 1fr) auto;
  }
  aside,
  aside.wide {
    width: 100%;
    max-height: 52dvh;
    border-top: 1px solid theme("colors.neutral.300");
  }
}
</style>
