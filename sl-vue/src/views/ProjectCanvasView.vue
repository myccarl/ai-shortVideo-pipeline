<script setup lang="ts">
import { tx, txServer } from "@/i18n";
// 项目画布（v2，对标 libtv 的节点画布）：
// 每个镜头一行 文案 → 首帧 → 视频版本（分叉），右侧汇成成片；选中节点后底部浮出面板直接改 / 重拍 / 换版本。
// 数据和操作与工作台完全相同（同一个 store、同一套后端接口），只是换了一种看法。
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, toRef, watch } from "vue";
import { RouterLink, useRouter } from "vue-router";
import { VueFlow, useVueFlow, type NodeDragEvent, type NodeMouseEvent } from "@vue-flow/core";
import ProjectStatusBadge from "@/components/workbench/ProjectStatusBadge.vue";
import ProductPicker from "@/components/ProductPicker.vue";
import SceneStudio from "@/components/canvas2/SceneStudio.vue";
import { DEMO_MODE } from "@/demo/mode";
import SceneArrangement from "@/components/canvas2/SceneArrangement.vue";
import SubjectEdge from "@/components/canvas2/SubjectEdge.vue";
import SubjectNode from "@/components/canvas2/SubjectNode.vue";
import MaterialNode from "@/components/canvas2/MaterialNode.vue";
import MaterialPanel from "@/components/canvas2/MaterialPanel.vue";
import CharacterNode from "@/components/canvas2/CharacterNode.vue";
import CharacterPanel from "@/components/canvas2/CharacterPanel.vue";
import TextNode from "@/components/canvas2/TextNode.vue";
import FrameNode from "@/components/canvas2/FrameNode.vue";
import VideoNode from "@/components/canvas2/VideoNode.vue";
import FinalNode from "@/components/canvas2/FinalNode.vue";
import RefreshMenu from "@/components/canvas2/RefreshMenu.vue";
import ShotPanel from "@/components/canvas2/ShotPanel.vue";
import FramePanel from "@/components/canvas2/FramePanel.vue";
import FinalsStudio from "@/components/canvas2/FinalsStudio.vue";
import PartStudio from "@/components/canvas2/PartStudio.vue";
import ComposeStudio from "@/components/canvas2/ComposeStudio.vue";
import FrameStudio from "@/components/canvas2/FrameStudio.vue";
import CompareOverlay from "@/components/canvas2/CompareOverlay.vue";
import ShotList from "@/components/canvas2/ShotList.vue";
import SectionNode from "@/components/canvas2/SectionNode.vue";
import CanvasMap from "@/components/canvas2/CanvasMap.vue";
import CanvasSearch from "@/components/canvas2/CanvasSearch.vue";
import type { SearchHit } from "@/components/canvas2/canvasSearch";
import { addGroup, fitGroups, groupOf, groupsByPlace, loadGroups, saveGroups, type ShotGroup } from "@/components/canvas2/canvasGroups";
import {
  buildCanvasGraph,
  usesDraft,
  CHARACTER_ID,
  clearPositions,
  FINAL_ID,
  frameId,
  isVertical,
  loadPositions,
  savePositions,
  sectionId,
  subjectId,
  shotIndexOf,
  textId,
  videoId,
  type SavedPositions,
} from "@/components/canvas2/canvasGraph";
import { toStudioShots } from "@/components/studio/studioTypes";
import { setVeto, type Stage } from "@/api/approval";
import type { TakeConfirmation } from "@/types/web";
import { buildAuthorizedAssetUrl, cancelTakes, extractApiError, projectCharacterUrl } from "@/api/webApi";
import { CONNECTION_LABELS, useStudioProject } from "@/composables/useStudioProject";
import type { MaterialDraft, UpdateShotPayload } from "@/types/web";

const props = defineProps<{ id: string }>();
const router = useRouter();

const FLOW_ID = "project-canvas";
const { fitView, zoomIn, zoomOut, viewport, getViewport, setViewport, findNode } = useVueFlow(FLOW_ID);

const creating = ref(false);
const entryBranch=ref<string>();
function exitStudio(){
  creating.value=false;
  entryBranch.value=undefined;
  if(router.currentRoute?.value.query.studio) {
    const query={...router.currentRoute.value.query};
    delete query.studio;
    void router.replace({query});
  }
}
const selectedNodeId = ref<string | null>(null);
const positions = reactive<SavedPositions>({});
const compact = window.matchMedia?.("(max-width: 767px)");
const showList = ref(!compact?.matches);
function adaptList() {
  showList.value = !compact?.matches;
}
onMounted(() => compact?.addEventListener("change", adaptList));
onUnmounted(() => compact?.removeEventListener("change", adaptList));
const productDraft = ref<string[] | null>(null);
const allGroups = ref<ShotGroup[]>([]);
const searching = ref(false);
const MAP_KEY = "sl-canvas-map";
const showMap = ref(!compact?.matches && localStorage.getItem(MAP_KEY) !== "off");
function toggleMap(): void {
  showMap.value = !showMap.value;
  localStorage.setItem(MAP_KEY, showMap.value ? "on" : "off");
}
const confirmStart = ref(false);
const confirmRecompose = ref(false);
/** 定格：正在截哪个镜头的哪一版，或直接改哪一张首帧 */
const grabbing = ref<{ index: number; version: number | null; frame?: number } | null>(null);
/** 正在给哪个镜头合成首帧 */
const composing = ref<number | null>(null);
/** 出正片：null = 没打开；{} = 全部样片；{ only } = 从某一镜进来 */
const finishing = ref<{ only?: number } | null>(null);
/** 正在选片段重拍的镜头 */
const parting = ref<{ index: number; version: number } | null>(null);
/** 正在并排对比的镜头下标 */
const compareIndex = ref<number | null>(null);
let fittedFor = "";

function resetLocal(): void {
  creating.value = false;
  addingMaterial.value = false;
  selectedNodeId.value = null;
  confirmStart.value = false;
  productDraft.value = null;
  compareIndex.value = null;
  grabbing.value = null;
  composing.value = null;
  finishing.value = null;
  parting.value = null;
  seenCounts.clear();
  countsBaselineFor = "";
  fittedFor = "";
  for (const k of Object.keys(positions)) delete positions[k];
  Object.assign(positions, loadPositions(props.id));
  searching.value = false;
  allGroups.value = loadGroups(props.id);
}

const { store, connectionState, sceneEvent } = useStudioProject(toRef(props, "id"), resetLocal);

const project = computed(() => store.currentProject);
watch(project, p=>{
  const target=router.currentRoute?.value.query.studio;
  if(p?.scene_studio_enabled && typeof target==="string" && !creating.value){
    entryBranch.value=target;
    creating.value=true;
  }
},{immediate:true});
const shots = computed(() => (project.value ? toStudioShots(project.value) : []));
const finalUrl = computed(() => {
  const video = project.value?.final_video;
  if (!video?.url) return "";
  // 合成会覆盖同一个文件，按成片版本刷新播放器。
  const url = buildAuthorizedAssetUrl(video.url);
  if (!video.video_id || url.startsWith("blob:")) return url;
  return url + (url.includes("?") ? "&" : "?") + "v=" + encodeURIComponent(video.video_id);
});
const aspectRatio = computed(() => {
  if (DEMO_MODE && project.value?.preferences?.style_name === "demo-film") return "16:9";
  const style = store.options?.styles.find((s) => s.value === project.value?.preferences?.style_name);
  return style?.aspect_ratio || "9:16";
});
const subjects = computed(() => project.value?.subjects ?? []);
const products = computed(() => subjects.value.filter((s) => s.kind === "product"));
/** 场景和道具 */
const materials = computed(() => subjects.value.filter((s) => s.kind !== "product"));
const addingMaterial = ref(false);
const selectedMaterial = computed(() => materials.value.find((m) => subjectId(m.id) === selectedNodeId.value) ?? null);
async function saveMaterial(draft: MaterialDraft): Promise<void> {
  const adding = addingMaterial.value;
  const id = await store.saveMaterialDraft(draft);
  if (!id || !adding) return;
  addingMaterial.value = false;
  selectedNodeId.value = subjectId(id);
}
async function removeMaterial(): Promise<void> {
  if (selectedMaterial.value && await store.removeMaterial(selectedMaterial.value.id)) selectedNodeId.value = null;
}
function openAddMaterial(): void {
  selectedNodeId.value = null;
  addingMaterial.value = true;
}
const character = computed(() => project.value?.character ?? null);
const characterImage = computed(() => {
  const c = character.value;
  return c?.has_image ? projectCharacterUrl(props.id, "used", c.version) : "";
});
const characterSelected = computed(() => !!character.value && selectedNodeId.value === CHARACTER_ID);
/** 图例只列画布上真的有的线 */
const legend = computed(() => [
  character.value && { color: "bg-blush-300", text: tx("人物") },
  products.value.length && { color: "bg-blue-300", text: tx("商品") },
  materials.value.length && { color: "bg-emerald-300", text: tx("场景和道具") },
  shots.value.some((s) => s.raw.first_frame_source === "chain") && { color: "bg-slate-500", text: tx("接上一镜") },
  shots.value.some((s) => s.raw.character_stale || s.raw.subject_stale?.length) && { color: "bg-amber-400", text: tx("待更新") },
].filter((x): x is { color: string; text: string } => !!x));
const selectedProduct = computed(() => products.value.find((p) => subjectId(p.id) === selectedNodeId.value));
const productShots = computed(() => {
  const product = selectedProduct.value;
  return product ? shots.value.filter((s) => s.raw.subject_refs?.includes(product.id)) : [];
});
async function saveProducts(): Promise<void> {
  if (productDraft.value && await store.saveProducts(productDraft.value)) {
    productDraft.value = null;
    selectedNodeId.value = null;
    setTimeout(fitAll, 50);
  }
}
function checkProducts(): void {
  if ((subjects.value.length || character.value) && !busy.value && !store.submitting) void store.loadProject(props.id, true);
}

// ── 分组 ──
const groups = computed(() => fitGroups(allGroups.value, shots.value));
const placeGroups = computed(() => groupsByPlace(shots.value, subjects.value));
function setGroups(next: ShotGroup[]): void {
  allGroups.value = next;
  saveGroups(props.id, next);
}
function makeGroup(from: number, to: number): void {
  setGroups(addGroup(groups.value, from, to, tx("第 {0} 组", [groups.value.length + 1])));
}
function changeGroup(id: string, change: Partial<ShotGroup>): void {
  setGroups(groups.value.map((g) => (g.id === id ? { ...g, ...change } : g)));
}
const renameGroup = (id: string, name: string): void => changeGroup(id, { name });
function removeGroup(id: string): void {
  if (selectedNodeId.value === sectionId(id)) selectedNodeId.value = null;
  setGroups(groups.value.filter((g) => g.id !== id));
}
function toggleGroup(id: string): void {
  const g = groups.value.find((x) => x.id === id);
  if (!g) return;
  const at = selectedNodeId.value ? shotIndexOf(selectedNodeId.value) : null;
  if (!g.collapsed && at != null && groupOf([g], at)) selectedNodeId.value = null;
  changeGroup(id, { collapsed: !g.collapsed });
}
/** 选中的镜头在收起的分组里：先把那一组展开 */
watch(() => selectedNodeId.value, (id) => {
  const at = id ? shotIndexOf(id) : null;
  const g = at == null ? undefined : groupOf(groups.value, at);
  if (g?.collapsed) changeGroup(g.id, { collapsed: false });
}, { flush: "sync" });

const graph = computed(() =>
  buildCanvasGraph({ character: character.value, characterImage: characterImage.value, subjects: subjects.value, shots: shots.value, finalUrl: finalUrl.value, aspectRatio: aspectRatio.value, positions, groups: groups.value }),
);
const nodes = computed(() => graph.value.nodes.map((n) => ({ ...n, selected: n.id === selectedNodeId.value })));

const status = computed(() => project.value?.status ?? "");
const busy = computed(() => ["generating", "postprod", "scripting"].includes(status.value));
const beforeStoryboard = computed(() => status.value === "scripting" || status.value === "planned");
const stalePick = computed(() => shots.value.some(s => s.raw.frame_pick_stale));
const estimate = computed(() => project.value?.cost?.estimated_total_cny ?? 0);
const overBudget = computed(() => !!project.value?.cost?.over_budget);
const durations = computed(() => (project.value?.video?.durations?.length ? project.value.video.durations : [5, 10]));

const selectedShot = computed(() => {
  const idx = selectedNodeId.value ? shotIndexOf(selectedNodeId.value) : null;
  return idx == null ? null : shots.value.find((s) => s.index === idx) ?? null;
});
const selectedVersionN = computed(() => {
  const m = selectedNodeId.value ? /^video-\d+-(\d+)$/.exec(selectedNodeId.value) : null;
  return m ? Number(m[1]) : null;
});

/** 选中的是首帧节点、并且这一镜还能出图 / 挑图（或已经出过图）：显示首帧面板 */
const framePanelShot = computed(() => {
  const s = selectedShot.value;
  if (!s || !selectedNodeId.value?.startsWith("frame-")) return null;
  return s.raw.frame_pickable || s.raw.frame_options?.length ? s : null;
});
async function setManual(stage: Stage, value: boolean) {
  const shot = stage === "frame" ? framePanelShot.value : selectedShot.value;
  if (!shot) return;
  const id = props.id;
  try {
    await setVeto(id, shot.index, stage, value);
    if (id === props.id) await store.loadProject(id, true);
  } catch (e) {
    store.error = extractApiError(e, tx("设置失败"));
  }
}
async function makeFrames(n: number, note: string, blind?: boolean, extra?: number): Promise<void> {
  if (selectedShot.value) await store.makeFrames(selectedShot.value.index, n, note, blind, extra);
}
async function pickFrame(n: number): Promise<void> {
  if (selectedShot.value) await store.pickFrame(selectedShot.value.index, n);
}

const partingShot = computed(() => shots.value.find((s) => s.index === parting.value?.index) ?? null);
const composingShot = computed(() => shots.value.find((s) => s.index === composing.value) ?? null);
const grabbingShot = computed(() => shots.value.find((s) => s.index === grabbing.value?.index) ?? null);
function openStudio(version: number | null, frame?: number): void {
  if (!selectedShot.value) return;
  store.clearFeedback();
  grabbing.value = { index: selectedShot.value.index, version, frame };
}
function goShoot(index: number): void {
  const shot = shots.value.find((s) => s.index === index);
  if (shot) selectedNodeId.value = videoId(index, shot.versions.length ? shot.currentVersion : null);
}
/** 挑它当首帧：已经拍过的镜头带到重拍面板，没拍的停在首帧节点 */
async function useGrabbed(index: number, n: number): Promise<void> {
  const shot = shots.value.find((s) => s.index === index);
  if (!shot || !(await store.pickFrame(index, n))) return;
  grabbing.value = null;
  composing.value = null;
  if (shot.isReviewing || shot.raw.reshootable) goShoot(index);
  else selectedNodeId.value = frameId(index);
  void fitShot(index);
}

const compareShot = computed(() => (compareIndex.value == null ? null : shots.value.find((s) => s.index === compareIndex.value) ?? null));

// 新版本生成完（项目不再忙）就自动打开并排对比：一次出了多版，或已通过的镜头重拍出了新版。
// 审核中镜头的普通单版重拍不弹（直接在节点上看），只重拍了片段的要弹：新版还没换上。进页面时已有的版本只当基线，不弹。
const seenCounts = new Map<number, number>();
let countsBaselineFor = "";
watch(
  () => {
    const p = project.value;
    if (!p) return "";
    if (["generating", "postprod", "scripting"].includes(p.status)) return `${p.id}|busy`;
    return `${p.id}|${shots.value.map((s) => `${s.index}:${s.versions.length}`).join(",")}`;
  },
  (token) => {
    const [pid, body] = token.split("|");
    if (!pid || body === "busy") return;
    const counts = (body ? body.split(",") : []).map((x) => x.split(":").map(Number) as [number, number]);
    if (countsBaselineFor !== pid) {
      countsBaselineFor = pid;
      seenCounts.clear();
      for (const [idx, n] of counts) seenCounts.set(idx, n);
      return;
    }
    let open: number | null = null;
    for (const [idx, n] of counts) {
      const prev = seenCounts.get(idx) ?? n;
      seenCounts.set(idx, n);
      const shot = shots.value.find((x) => x.index === idx);
      // 批量更新已选用新版本，无需再弹出挑选窗口。
      if (shot?.currentVersion === n && project.value?.status === "completed") continue;
      if (open == null && shot && n > prev && (n - prev >= 2 || !shot.isReviewing || shot.currentVersion !== n)) open = idx;
    }
    if (open != null) compareIndex.value = open;
  },
);

// ── 视口 ──
function fitAll(): void {
  void fitView({ padding: 0.15, duration: 300 });
}

/** 把某个镜头的整行放进视野，并往上让出底部面板的位置 */
async function fitShot(index: number, duration = 300): Promise<void> {
  await nextTick(); // 刚展开的分组，等节点先摆出来
  const ids = graph.value.nodes.filter((n) => shotIndexOf(n.id) === index).map((n) => n.id);
  for (const pid of shots.value.find((s) => s.index === index)?.raw.subject_refs ?? []) {
    ids.push(subjectId(pid));
  }
  await fitView({ nodes: ids, padding: 0.3, duration, maxZoom: 1 });
  const vp = getViewport();
  await setViewport({ ...vp, y: vp.y - PANEL_LIFT }, { duration: duration ? 150 : 0 });
}
const PANEL_LIFT = 110;

function focusShot(index: number): void {
  if (!shots.value.some((s) => s.index === index)) return;
  if (compact?.matches) showList.value = false;
  addingMaterial.value = false;
  selectedNodeId.value = textId(index);
  void fitShot(index);
}

function goTo(hit: SearchHit): void {
  searching.value = false;
  if (hit.index != null) return focusShot(hit.index);
  addingMaterial.value = false;
  selectedNodeId.value = hit.id;
  void fitView({ nodes: [hit.id], padding: 0.4, duration: 300, maxZoom: 1 });
}
const canSearch = computed(() => !!project.value && !beforeStoryboard.value && shots.value.length > 0);
function openSearch(): void {
  if (canSearch.value) searching.value = true;
}

function onNodesInitialized(): void {
  if (fittedFor === props.id) return;
  fittedFor = props.id;
  const p = project.value;
  if (DEMO_MODE && p?.preferences?.style_name === "demo-film") {
    // Start close enough to see the final and its inputs. All nodes remain accessible via Fit.
    const middle = Math.floor(p.shots.length / 2);
    void fitView({ nodes: compact?.matches ? [FINAL_ID] : [textId(middle - 1), textId(middle), FINAL_ID], padding: 0.12, maxZoom: 1 });
    return;
  }
  if (p?.status === "reviewing" && p.current_review_index != null) {
    const shot = shots.value.find((s) => s.index === p.current_review_index);
    if (shot) {
      selectedNodeId.value = videoId(shot.index, shot.versions.length ? shot.currentVersion : null);
      void fitShot(shot.index, 0);
      return;
    }
  }
  void fitView({ padding: 0.15 });
}

// 审核推进到下一个镜头时，跟过去
watch(
  () => project.value?.current_review_index,
  (idx, prev) => {
    if (idx != null && prev != null && idx !== prev) {
      const shot = shots.value.find((s) => s.index === idx);
      if (shot) selectedNodeId.value = videoId(shot.index, shot.versions.length ? shot.currentVersion : null);
    }
  },
);

// ── 交互 ──
function onNodeClick({ node }: NodeMouseEvent): void {
  addingMaterial.value = false;
  selectedNodeId.value = node.id;
}

/** 拖展开的分组：里面的节点一起走 */
let carried: { x: number; y: number; members: { id: string; x: number; y: number }[] } | null = null;
function onNodeDragStart({ node }: NodeDragEvent): void {
  const data = graph.value.nodes.find((n) => n.id === node.id)?.data;
  carried = null;
  if (data?.kind !== "section" || data.group.collapsed) return;
  const members = graph.value.nodes.filter((n) => {
    const index = shotIndexOf(n.id);
    return index != null && !!groupOf([data.group], index);
  });
  carried = { ...node.position, members: members.map((n) => ({ id: n.id, ...n.position })) };
}
function onNodeDrag({ node }: NodeDragEvent): void {
  if (!carried) return;
  for (const m of carried.members) {
    const live = findNode(m.id);
    if (live) live.position = { x: m.x + node.position.x - carried.x, y: m.y + node.position.y - carried.y };
  }
}

function onNodeDragStop({ node, nodes: dragged }: NodeDragEvent): void {
  if (carried) {
    for (const m of carried.members) {
      positions[m.id] = { x: Math.round(m.x + node.position.x - carried.x), y: Math.round(m.y + node.position.y - carried.y) };
    }
    carried = null;
  } else for (const n of dragged) positions[n.id] = { x: Math.round(n.position.x), y: Math.round(n.position.y) };
  savePositions(props.id, { ...positions });
}

function resetLayout(): void {
  for (const k of Object.keys(positions)) delete positions[k];
  clearPositions(props.id);
  setTimeout(fitAll, 50);
}

function onKeydown(e: KeyboardEvent): void {
  if (creating.value) return;
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k" && canSearch.value) {
    e.preventDefault();
    if (!productDraft.value && !finishing.value && !grabbing.value && composing.value == null && !parting.value && compareIndex.value == null) openSearch();
    return;
  }
  const t = e.target as HTMLElement | null;
  if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT" || t.isContentEditable)) return;
  if (productDraft.value) {
    if (e.key === "Escape") productDraft.value = null;
    return;
  }
  if (finishing.value) {
    if (e.key === "Escape") finishing.value = null;
    return;
  }
  if (compareIndex.value != null || grabbing.value || composing.value != null || parting.value) return;
  if (e.key === "Escape") {
    selectedNodeId.value = null;
    addingMaterial.value = false;
  }
  else if (e.key === "/") {
    e.preventDefault();
    openSearch();
  }
  else if (e.key === "f" || e.key === "F") fitAll();
  else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    if (!shots.value.length) return;
    const cur = selectedShot.value ? shots.value.findIndex((s) => s.index === selectedShot.value!.index) : -1;
    const next = shots.value[Math.max(0, Math.min(shots.value.length - 1, cur + (e.key === "ArrowDown" ? 1 : -1)))];
    if (next) {
      e.preventDefault();
      focusShot(next.index);
    }
  }
}

onMounted(() => window.addEventListener("focus", checkProducts));
onUnmounted(() => window.removeEventListener("focus", checkProducts));
onMounted(() => window.addEventListener("keydown", onKeydown));
onUnmounted(() => window.removeEventListener("keydown", onKeydown));

// ── 操作（与工作台同一套 store 动作）──
async function saveShot(payload: UpdateShotPayload): Promise<void> {
  if (selectedShot.value) await store.saveShot(selectedShot.value.index, payload);
}
/** 下一镜的首帧是不是接这一镜结尾画面 */
function nextChained(index: number): boolean {
  const i = shots.value.findIndex((s) => s.index === index);
  return shots.value[i + 1]?.raw.first_frame_source === "chain";
}
async function reshoot(note: string, candidates: number): Promise<void> {
  if (selectedShot.value) await store.reshootClip(selectedShot.value.index, { note, candidates });
}
async function recompose(): Promise<void> {
  confirmRecompose.value = false;
  await store.recompose();
}
const queuedBatch = computed(() => shots.value.find(s => s.raw.take_batch?.status === "queued")?.raw.take_batch);
async function cancelBatch() {
  if (!queuedBatch.value) return;
  try {
    await cancelTakes(props.id, queuedBatch.value.batch_id);
    await store.loadProject(props.id, true);
  } catch (e) {
    store.error = extractApiError(e, tx("取消失败"));
  }
}
async function purchase(note: string, candidates: number, confirmation: TakeConfirmation) {
  const shot = selectedShot.value;
  if (!shot) return;
  const payload = { note, candidates, ...confirmation };
  if (shot.isReviewing) await store.reviewClip(shot.index, { ...payload, action: "regenerate" });
  else await store.reshootClip(shot.index, payload);
  if (project.value?.id === props.id && !store.error) await store.loadProject(props.id, true);
}

async function regenerate(note: string, candidates: number): Promise<void> {
  if (selectedShot.value) await store.reviewClip(selectedShot.value.index, { action: "regenerate", note, candidates });
}
async function continueShot(): Promise<void> {
  if (selectedShot.value) await store.reviewClip(selectedShot.value.index, { action: "continue" });
}
async function useVersion(n: number, shotIndex = selectedShot.value?.index): Promise<void> {
  if (shotIndex == null) return;
  if (!(await store.selectVersion(shotIndex, n))) return;
  selectedNodeId.value = videoId(shotIndex, n);
  // 下一镜是接这一镜结尾拍的、现在接不上了：直接跳过去，面板里一键按新结尾重拍
  const pos = shots.value.findIndex((s) => s.index === shotIndex);
  const next = shots.value[pos + 1];
  if (next?.raw.chain_stale) {
    compareIndex.value = null;
    focusShot(next.index);
  }
}
async function rechain(candidates: number): Promise<void> {
  const shot = selectedShot.value;
  if (!shot) return;
  if (shot.isReviewing) await store.reviewClip(shot.index, { action: "regenerate", note: RECHAIN_NOTE, candidates });
  else await store.reshootClip(shot.index, { rechain: true, candidates });
}
const RECHAIN_NOTE = tx("接上一段新的结尾画面");
const draftCount = computed(() => shots.value.filter(usesDraft).length);
const draftChoice = computed(() => project.value?.video?.draft_choice);
async function startGeneration(): Promise<void> {
  confirmStart.value = false;
  await store.startGenerate();
}
</script>

<template>
  <div class="fixed inset-0 z-40 flex flex-col bg-[#ececec] text-neutral-900 outline-none">
    <SceneStudio v-if="creating && project && (project.scene_studio_enabled || DEMO_MODE)" :key="project.id"
      :project="project" :demo="DEMO_MODE" :event="sceneEvent" :connection="connectionState" :initial-branch="entryBranch" @close="exitStudio" />
    <!-- 顶栏 -->
    <div class="h-12 shrink-0 flex items-center gap-1 md:gap-3 px-2 md:px-4 border-b border-neutral-200 bg-white">
      <button type="button" class="w-8 h-8 rounded-full hover:bg-neutral-100 text-neutral-500" :title="tx('回到工作台')" @click="router.push({ name: 'workbench', params: { id } })">←</button>
      <template v-if="project">
        <h1 class="hidden md:block font-serif text-[18px] tracking-wide truncate max-w-[40vw]" data-testid="cv-title">{{ project.title }}</h1>
        <div class="hidden md:block"><ProjectStatusBadge :status="project.status" :queue="project.queue" /></div>
        <span class="text-[11px] text-neutral-500 hidden md:inline">{{ tx("{0} 个镜头 · {1} 秒", [shots.length, shots.reduce((a, s) => a + s.duration, 0)]) }}</span>
      </template>
      <div class="ml-auto flex items-center gap-1 md:gap-2 text-xs whitespace-nowrap">
        <span class="hidden lg:flex items-center gap-1 text-neutral-500">
          <span :class="['w-1.5 h-1.5 rounded-full', connectionState === 'open' ? 'bg-emerald-600' : 'bg-amber-500']" />{{ CONNECTION_LABELS[connectionState] ?? tx("连接中") }}
        </span>
        <button v-if="status === 'planned' || status === 'storyboard_ready'" type="button" :class="['rounded-sm border border-neutral-200 px-3 py-1.5 hover:bg-neutral-50', confirmStart && 'hidden md:block']" data-testid="cv-products" @click="productDraft = products.map(p => p.id)">{{ tx("项目商品 · {0}", [products.length]) }}</button>
        <template v-if="status === 'storyboard_ready'">
          <template v-if="confirmStart">
            <div class="absolute top-14 right-3 z-30 bg-white rounded-xl shadow-lg p-3 max-h-[45vh] overflow-auto max-w-[90vw]" data-testid="cv-frame-summary">
              <fieldset v-if="draftChoice" class="mb-4 w-[330px] max-w-full whitespace-normal" data-testid="cv-draft-choice">
                <legend class="mb-2 font-serif text-lg">{{ tx("怎么拍") }}</legend>
                <div class="grid grid-cols-2 gap-2">
                  <button
                    v-for="o in [{ on: true, name: tx('先拍样片'), price: draftChoice.draft_cny, about: tx('480p，看过再出正片') }, { on: false, name: tx('直接拍'), price: draftChoice.normal_cny, about: tx('{0}，一次拍好', [draftChoice.normal_resolution]) }]"
                    :key="String(o.on)" type="button" :aria-pressed="draftChoice.enabled === o.on" :disabled="store.submitting"
                    :class="['border px-3 py-3 text-left transition', draftChoice.enabled === o.on ? 'border-neutral-900 bg-gold-100' : 'border-neutral-200 hover:border-gold-500']"
                    :data-testid="o.on ? 'cv-draft-on' : 'cv-draft-off'" @click="draftChoice.enabled === o.on || store.setDraftMode(o.on)"
                  >
                    <span class="block font-serif text-base">{{ o.name }}</span>
                    <span class="mt-1 block tabular-nums">{{ tx("约 ¥{0}", [o.price.toFixed(2)]) }}</span>
                    <span class="mt-1 block leading-4 text-neutral-500">{{ o.about }}</span>
                  </button>
                </div>
                <p v-if="draftChoice.enabled" class="mt-2 leading-5 text-neutral-500">{{ tx("正片另外收费，只收你选中的镜头；全部出 1080p 正片约 ¥{0}。样片 14 天内有效。", [draftChoice.final_cny.toFixed(2)]) }}</p>
              </fieldset>
              <strong>{{ tx("本次拍摄 · 约 ¥{0}", [estimate.toFixed(2)]) }}</strong>
              <p v-if="character?.stale" class="mt-2 max-w-[260px] whitespace-normal rounded bg-amber-100 p-2 leading-5 text-amber-700">
                {{ tx("{0}有新定妆照，现在拍用的还是旧图。", [character.title]) }}
                <button type="button" class="font-medium underline underline-offset-2" :disabled="store.submitting" @click="store.syncCharacter()">{{ tx("改用新图") }}</button>
              </p>
              <div v-for="s in shots" :key="s.index" class="flex items-center gap-2 mt-2">
                <img v-if="s.raw.frame_pick && s.raw.first_frame_url" :src="buildAuthorizedAssetUrl(s.raw.first_frame_url)" alt="" class="w-10 h-12 object-contain rounded" />
                {{ tx("镜头 {0} · {1}", [s.no, s.raw.frame_pick_stale ? tx("首帧已过期，请取消或重选") : s.raw.frame_pick ? tx("手选 #") + s.raw.frame_pick : tx("自动首帧")]) }}
              </div>
            </div>
            <button type="button" :disabled="store.submitting || stalePick || overBudget" class="px-3 py-1.5 rounded-sm bg-neutral-900 text-white disabled:opacity-40" data-testid="cv-start-confirm" @click="startGeneration">{{ tx("确认生成 · 约 ¥{0}", [estimate.toFixed(2)]) }}</button>
            <button type="button" class="px-2 py-1.5 rounded-sm text-neutral-700 hover:bg-neutral-100" @click="confirmStart = false">{{ tx("取消") }}</button>
          </template>
          <button v-else type="button" :disabled="store.submitting || (overBudget && !draftChoice)" class="px-4 py-1.5 rounded-sm bg-neutral-900 text-white disabled:opacity-40" data-testid="cv-start" @click="confirmStart = true">{{ tx("开始生成") }}</button>
        </template>
        <button v-if="project && (project.scene_studio_enabled || DEMO_MODE)" class="rounded-sm bg-blue-700 text-white px-3 py-1.5" @click="creating = true">{{ tx("创作模式") }}</button>
        <SceneArrangement v-if="project?.scene_graph_enabled && !DEMO_MODE" :render-enabled="project.scene_render_enabled" :key="project.id" :project-id="project.id" />
        <button v-if="project && status === 'completed' && draftCount && !DEMO_MODE" type="button" :disabled="store.submitting" class="sheen border border-gold-500 bg-gold-100 px-3 py-1.5 text-neutral-900 disabled:opacity-40" data-testid="cv-finals-open" @click="finishing = {}">{{ tx("出正片 · {0} 镜", [draftCount]) }}</button>
        <RefreshMenu v-if="project && status === 'completed'" :key="project.id" :project="project">
          <template v-if="project.final_stale">
            <template v-if="confirmRecompose">
              <button type="button" :disabled="store.submitting" class="px-3 py-1.5 rounded-sm bg-neutral-900 text-white" data-testid="cv-recompose-confirm" @click="recompose">{{ tx("确认重新合成 · 约 ¥{0}", [(project.recompose_cost_cny ?? 0).toFixed(2)]) }}</button>
              <button type="button" class="px-2 py-1.5 rounded-sm text-neutral-700 hover:bg-neutral-100" @click="confirmRecompose = false">{{ tx("取消") }}</button>
            </template>
            <button v-else type="button" :disabled="store.submitting" class="px-4 py-1.5 rounded-sm bg-rose-600 text-white" :title="tx('换过镜头版本，成片还是旧的')" data-testid="cv-recompose" @click="confirmRecompose = true">{{ tx("重新合成成片") }}</button>
          </template>
        </RefreshMenu>
        <button v-if="queuedBatch && busy" type="button" class="text-rose-700" @click="cancelBatch">{{ tx("取消排队") }}</button>
        <button v-if="status === 'interrupted'" type="button" :disabled="store.submitting" class="px-3 py-1.5 rounded-sm bg-rose-600 text-white" @click="store.resume()">{{ tx("从中断处续跑") }}</button>
        <button type="button" class="hidden sm:block px-3 py-1.5 rounded-sm hover:bg-neutral-100 text-neutral-700" @click="router.push({ name: 'workbench', params: { id } })">{{ tx("工作台") }}</button>
      </div>
    </div>
    <div v-if="productDraft" class="absolute inset-0 z-30 flex items-center justify-center bg-ink/70 p-4" @click.self="productDraft = null">
      <section role="dialog" :aria-label="tx('项目商品')" class="w-full max-w-2xl rounded-2xl bg-white p-5 shadow-xl">
        <ProductPicker v-model="productDraft" />
        <p v-if="shots.length" class="mt-3 text-xs text-amber-700">{{ tx("增减商品会重新分配镜头引用。已生成的首帧会保留，商品变化的镜头要重新挑选。") }}</p>
        <p v-if="store.error" class="mt-2 text-sm text-rose-700">{{ txServer(store.error) }}</p>
        <div class="mt-4 flex justify-end gap-3 text-sm">
          <button type="button" @click="productDraft = null">{{ tx("取消") }}</button>
          <button type="button" class="rounded-sm bg-neutral-900 px-4 py-2 text-white disabled:opacity-40" :disabled="store.submitting" @click="saveProducts">{{ tx("保存商品") }}</button>
        </div>
      </section>
    </div>
    <div v-if="busy" class="h-0.5 bg-neutral-200 shrink-0">
      <div class="h-full bg-gold-500 transition-all duration-500" :style="{ width: `${Math.max(4, store.progressPercent)}%` }" />
    </div>
    <div v-if="store.error" class="shrink-0 bg-rose-100 border-b border-rose-100 px-4 py-1.5 text-xs text-rose-700 flex items-center justify-between">
      <span>{{ txServer(store.error) }}</span>
      <button type="button" class="underline" @click="store.clearFeedback()">{{ tx("关闭") }}</button>
    </div>
    <div v-else-if="project?.error && status === 'completed'" role="alert" class="bg-rose-100 px-4 py-2 text-xs text-rose-700">{{ txServer(project.error) }}</div>
    <div v-else-if="store.notice" class="shrink-0 bg-emerald-100 border-b border-emerald-100 px-4 py-1.5 text-xs text-emerald-700 flex items-center justify-between">
      <span>{{ txServer(store.notice) }}</span>
      <button type="button" class="underline" @click="store.clearFeedback()">{{ tx("关闭") }}</button>
    </div>

    <div v-if="store.loading && !project" class="flex-1 flex items-center justify-center text-neutral-500 text-sm">{{ tx("正在加载项目…") }}</div>

    <div v-else-if="project && beforeStoryboard" class="flex-1 flex flex-col items-center justify-center gap-3 text-sm text-neutral-500">
      <div>{{ status === "scripting" ? txServer(store.progressMessage) || tx("正在写稿…") : tx("先在工作台选一个方案，分镜出来后就能在画布上编辑。") }}</div>
      <button type="button" class="px-4 py-1.5 rounded-sm bg-neutral-900 text-white text-xs" @click="router.push({ name: 'workbench', params: { id } })">{{ tx("去工作台") }}</button>
    </div>

    <div v-else-if="project" class="flex-1 min-h-0 flex" data-testid="project-canvas">
      <!-- 左侧镜头列表（独立一栏，不压住节点） -->
      <ShotList
        v-if="showList && shots.length" :shots="shots" :groups="groups" :selected="selectedShot?.index ?? null" :can-group-by-place="placeGroups.length > 1"
        @focus="focusShot" @close="showList = false" @group="makeGroup" @group-by-place="setGroups(placeGroups)"
        @toggle="toggleGroup" @remove="removeGroup" @rename="renameGroup"
      />
      <div class="flex-1 min-w-0 relative">
      <VueFlow
        :id="FLOW_ID"
        :nodes="nodes"
        :edges="graph.edges"
        :min-zoom="0.1"
        :max-zoom="2"
        :nodes-connectable="false"
        :elements-selectable="false"
        :delete-key-code="null"
        :zoom-on-double-click="false"
        class="cv-flow satin-flow"
        @node-click="onNodeClick"
        @node-drag-start="onNodeDragStart"
        @node-drag="onNodeDrag"
        @node-drag-stop="onNodeDragStop"
        @pane-click="selectedNodeId = null; addingMaterial = false"
        @nodes-initialized="onNodesInitialized"
      >
        <template #edge-subject="p"><SubjectEdge v-bind="p" /></template>
        <template #node-subject="p"><SubjectNode :data="p.data" :selected="p.selected" /></template>
        <template #node-material="p"><MaterialNode :data="p.data" :selected="p.selected" /></template>
        <template #node-character="p"><CharacterNode :data="p.data" :selected="p.selected" /></template>
        <template #node-section="p">
          <SectionNode :data="p.data" :selected="p.selected" @toggle="toggleGroup(p.data.group.id)" @rename="renameGroup(p.data.group.id, $event)" @remove="removeGroup(p.data.group.id)" />
        </template>
        <template #node-text="p"><TextNode :data="p.data" :selected="p.selected" /></template>
        <template #node-frame="p"><FrameNode :data="p.data" :selected="p.selected" /></template>
        <template #node-video="p"><VideoNode :data="p.data" :selected="p.selected" /></template>
        <template #node-final="p"><FinalNode :data="p.data" :selected="p.selected" /></template>
      </VueFlow>

      <div class="absolute left-3 top-3 flex gap-2 text-xs">
        <button v-if="!showList && shots.length" type="button" class="px-3 py-1.5 rounded-sm bg-white border border-neutral-200 shadow-sm" @click="showList = true">{{ tx("☰ 镜头") }}</button>
        <button
          v-if="shots.length && !DEMO_MODE" type="button" :disabled="busy || store.submitting" data-testid="cv-add-material"
          class="film border border-ink bg-ink px-3.5 py-1.5 tracking-wide text-white shadow-sm transition-colors hover:bg-white hover:text-ink disabled:opacity-40"
          @click="openAddMaterial"
        ><span class="hidden sm:inline">{{ tx("＋ 场景 / 道具") }}</span><span class="sm:hidden" :aria-label="tx('＋ 场景 / 道具')">＋</span></button>
      </div>

      <!-- 右上：视图控制 -->
      <div class="absolute right-3 top-3 flex items-center gap-1 rounded-sm bg-white border border-neutral-200 shadow-sm px-1.5 py-1 text-xs text-neutral-700">
        <button type="button" class="hidden md:block w-7 h-7 rounded-full hover:bg-neutral-100" :title="tx('缩小')" @click="zoomOut()">−</button>
        <span class="hidden md:inline w-10 text-center tabular-nums">{{ Math.round(viewport.zoom * 100) }}%</span>
        <button type="button" class="hidden md:block w-7 h-7 rounded-full hover:bg-neutral-100" :title="tx('放大')" @click="zoomIn()">＋</button>
        <button type="button" class="px-2 h-7 rounded-sm hover:bg-neutral-100" :title="tx('全部显示（F）')" @click="fitAll">{{ tx("全部") }}</button>
        <button type="button" class="px-2 h-7 rounded-sm hover:bg-neutral-100" :title="tx('恢复默认排列')" data-testid="cv-reset-layout" @click="resetLayout">{{ tx("整理") }}</button>
        <button type="button" :class="['hidden px-2 h-7 rounded-sm hover:bg-neutral-100 md:block', showMap && 'bg-gold-100']" :aria-pressed="showMap" data-testid="cv-map-toggle" @click="toggleMap">{{ tx("小地图") }}</button>
        <button type="button" class="px-2 h-7 rounded-sm hover:bg-neutral-100" :title="tx('搜索（/ 或 Ctrl+K）')" data-testid="cv-search-open" @click="openSearch">{{ tx("搜索") }}</button>
      </div>
      <CanvasMap v-if="showMap" class="absolute right-3 top-14 z-[5] hidden md:block" :flow-id="FLOW_ID" :selected-id="selectedNodeId" />
      <CanvasSearch v-if="searching" :input="{ shots, subjects, character, groups }" @go="goTo" @close="searching = false" />
      <div v-show="!selectedShot && !selectedProduct && !characterSelected && !selectedMaterial && !addingMaterial" class="pointer-events-none absolute inset-x-4 bottom-3 hidden items-center justify-between text-[12px] text-neutral-700 md:flex">
        <ul class="flex gap-4" data-testid="cv-legend">
          <li v-for="l in legend" :key="l.text" class="flex items-center gap-1.5"><span :class="['h-[2px] w-6', l.color]" />{{ l.text }}</li>
        </ul>
        <span id="canvas-node-help">{{ tx("拖动节点调整位置 · ↑↓ 切镜头 · / 搜索 · F 全部显示") }}</span>
      </div>

      <!-- 底部：选中镜头的生成面板 -->
      <div v-if="addingMaterial || selectedMaterial" class="absolute inset-x-3 bottom-3 z-10 flex justify-center pointer-events-none">
        <MaterialPanel
          :key="addingMaterial ? 'new' : selectedMaterial!.id"
          :material="addingMaterial ? null : selectedMaterial" :used-ids="materials.map((m) => m.id)" :shots="shots"
          :submitting="store.submitting || busy"
          @save="saveMaterial" @remove="removeMaterial" @focus="focusShot"
          @close="addingMaterial = false; selectedNodeId = null"
        />
      </div>
      <div v-else-if="characterSelected && character" class="absolute inset-x-3 bottom-3 z-10 flex justify-center pointer-events-none">
        <CharacterPanel
          :project-id="id" :character="character" :shots="shots"
          :completed="status === 'completed'" :submitting="store.submitting || busy"
          @sync="store.syncCharacter()" @focus="focusShot" @close="selectedNodeId = null"
        />
      </div>
      <div v-else-if="selectedProduct" class="absolute inset-x-3 bottom-3 z-10 flex justify-center pointer-events-none">
        <section class="cv-panel w-full max-w-lg p-4 text-sm space-y-3" data-testid="cv-subject-panel">
          <div class="flex items-center gap-3">
            <h2 class="truncate font-serif text-xl">{{ selectedProduct.title }}</h2>
            <RouterLink class="ml-auto shrink-0 text-xs text-blue-600" to="/ecom/products">{{ tx("查看商品库") }}</RouterLink>
            <button type="button" class="text-neutral-500" :aria-label="tx('关闭')" @click="selectedNodeId = null">✕</button>
          </div>
          <p v-if="selectedProduct.appearance" class="text-xs text-neutral-500 line-clamp-2">{{ selectedProduct.appearance }}</p>
          <div v-if="selectedProduct.stale" class="flex items-center gap-3 rounded-xl bg-amber-100 p-3 text-xs text-amber-700">
            <span>{{ tx("商品有更新。同步会更新项目里的商品资料，不会自动重拍。") }}</span>
            <button type="button" class="shrink-0 rounded-sm bg-amber-700 text-white px-3 py-1.5" :disabled="store.submitting || busy" data-testid="cv-sync" @click="store.saveProducts()">{{ tx("同步到项目") }}</button>
          </div>
          <div class="flex flex-wrap items-center gap-2 text-xs">
            <span class="text-neutral-500">{{ productShots.length ? tx("用到这个商品的镜头") : tx("还没有镜头使用，点文案节点可以勾选商品。") }}</span>
            <button v-for="s in productShots" :key="s.index" type="button" class="rounded-sm bg-neutral-100 px-3 py-1.5 hover:bg-blue-50" @click="focusShot(s.index)">{{ tx("镜头 {0}", [s.no]) }}</button>
          </div>
        </section>
      </div>
      <div v-else-if="framePanelShot" class="absolute inset-x-3 bottom-3 z-10 flex justify-center pointer-events-none">
        <FramePanel
          :shot="framePanelShot"
          :submitting="store.submitting || busy"
          :after-first="shots.findIndex((s) => s.index === framePanelShot!.index) > 0"
          @present="store.present"
          @veto="setManual('frame', $event)"
          @make="makeFrames"
          @pick="pickFrame"
          @edit="(n) => openStudio(selectedShot!.versions.length ? selectedShot!.currentVersion : null, n)"
          :can-compose="!!project.frame_compose && !DEMO_MODE"
          @compose="store.clearFeedback(); composing = framePanelShot!.index"
          @shoot="goShoot(framePanelShot!.index)"
          @close="selectedNodeId = null"
        />
      </div>
      <div v-else-if="selectedShot" class="absolute inset-x-3 bottom-3 z-10 flex justify-center pointer-events-none">
        <ShotPanel
          :project-id="id"
          @veto="setManual('video', $event)"
          @purchase="purchase"
          :shot="selectedShot"
          :subjects="subjects"
          :version-n="selectedVersionN"
          :durations="durations"
          :chars-per-sec="store.options?.narration_chars_per_sec || 8.2"
          :submitting="store.submitting || busy"
          :continue-extra="project.cost.continue_extra_cny"
          :next-chained="nextChained(selectedShot.index)"
          :final-made="!!finalUrl"
          :can-grab="!DEMO_MODE"
          @grab="(v) => openStudio(v)"
          @part="(version) => { store.clearFeedback(); parting = { index: selectedShot!.index, version }; }"
          @unpick="pickFrame(0)"
          :drafts="!!project.video?.drafts"
          @finals="finishing = { only: selectedShot!.index }"
          :shot-param-options="store.options?.shot_params"
          @save="saveShot"
          @edit-script="(p) => store.editScript(selectedShot!.index, p)"
          @regenerate="regenerate"
          @reshoot="reshoot"
          @rechain="rechain"
          @continue="continueShot"
          @present="(i, stage, order) => { if (!compareShot) store.present(i, stage, order) }"
          @use-version="useVersion"
          @compare="compareIndex = selectedShot.index"
          @close="selectedNodeId = null"
        />
      </div>

      <FinalsStudio v-if="finishing" :project-id="id" :shots="shots" :vertical="isVertical(aspectRatio)" :only="finishing.only" @close="finishing = null" />
      <PartStudio v-if="partingShot" :key="partingShot.index" :project-id="id" :shot="partingShot" :version-n="parting!.version" :vertical="isVertical(aspectRatio)" @close="parting = null" />
      <ComposeStudio
        v-if="composingShot && project.frame_compose"
        :key="composingShot.index"
        :project-id="id" :shot="composingShot" :shots="shots" :character="project.character ?? null" :subjects="subjects"
        :offer="project.frame_compose" :vertical="isVertical(aspectRatio)" :submitting="store.submitting || busy" :error="store.error"
        @compose="store.composeFrame" @use="useGrabbed" @close="composing = null"
      />
      <FrameStudio
        v-if="grabbingShot"
        :key="grabbingShot.index"
        :shot="grabbingShot" :shots="shots" :version-n="grabbing!.version" :frame-n="grabbing!.frame"
        :vertical="isVertical(aspectRatio)" :submitting="store.submitting || busy" :error="store.error"
        @grab="store.grabFrame" @edit="store.editFrame" @use="useGrabbed" @close="grabbing = null"
      />
      <CompareOverlay
        v-if="compareShot"
        :shot="compareShot"
        :vertical="isVertical(aspectRatio)"
        :can-pick="compareShot.isReviewing || !!compareShot.raw.reshootable"
        :submitting="store.submitting"
        @present="store.present"
        @pick="(n) => useVersion(n, compareShot!.index)"
        @close="compareIndex = null"
      />
      </div>
    </div>

    <div v-else class="flex-1 flex items-center justify-center text-neutral-500 text-sm">{{ tx("项目不存在或已被删除") }}</div>
  </div>
</template>

<style>
.cv-flow .vue-flow__node { cursor: grab; }
/* 分组框只有标题栏能点，框里空白处照样拖动画布 */
.cv-flow .vue-flow__node-section { pointer-events: none !important; }
.cv-flow .vue-flow__handle {
  width: 6px;
  height: 6px;
  background: theme("colors.white");
  border: 1px solid theme("colors.neutral.400");
}
.cv-flow .cv-handle-character { border-color: theme("colors.blush.600"); }
.cv-flow .cv-handle-material { border-color: theme("colors.emerald.600"); }
.cv-flow .cv-handle-product { border-color: theme("colors.blue.600"); }

.cv-panel {
  pointer-events: auto;
  border-top: 1px solid theme("colors.gold.500");
  background: theme("colors.white");
  box-shadow: theme("boxShadow.2xl");
}

/* 细线：浅色是制作顺序，黑色汇入成片，人物和商品各有自己的颜色 */
.cv-flow .vue-flow__edge-path { stroke: theme("colors.slate.600"); stroke-width: 1.1; }
.cv-flow .edge-current .vue-flow__edge-path { stroke: theme("colors.slate.300"); stroke-width: 1.4; }
.cv-flow .edge-final .vue-flow__edge-path { stroke: theme("colors.gold.500"); stroke-width: 1.4; }
.cv-flow .edge-pending .vue-flow__edge-path { stroke: theme("colors.slate.600"); stroke-dasharray: 3 5; }
.cv-flow .edge-character .vue-flow__edge-path { stroke: theme("colors.blush.300"); stroke-width: 1.3; }
.cv-flow .edge-subject .vue-flow__edge-path { stroke: theme("colors.blue.300"); stroke-width: 1.3; }
.cv-flow .edge-material .vue-flow__edge-path { stroke: theme("colors.emerald.300"); stroke-width: 1.3; }
.cv-flow .edge-asset-stale .vue-flow__edge-path { stroke: theme("colors.amber.400"); stroke-width: 1.8; stroke-dasharray: 6 5; }
.cv-flow .edge-chain .vue-flow__edge-path { stroke: theme("colors.slate.500"); stroke-width: 1.2; stroke-dasharray: 5 5; }
.cv-flow .edge-chain .vue-flow__edge-text { fill: theme("colors.slate.200"); }
.cv-flow .edge-chain-stale .vue-flow__edge-path { stroke: theme("colors.rose.400"); stroke-width: 1.8; }
.cv-flow .edge-chain-stale .vue-flow__edge-text { fill: theme("colors.rose.300"); }
.cv-flow .vue-flow__edge-textbg { fill: theme("colors.neutral.900"); }

/* 流光：借用连线自带的那条透明感应线，素材沿线流向镜头，镜头流向成片 */
.cv-flow :is(.edge-final, .edge-current, .edge-character, .edge-subject, .edge-material):not(.edge-pending) .vue-flow__edge-interaction {
  stroke: theme("colors.gold.200");
  stroke-opacity: 0.95;
  stroke-width: 2.4;
  stroke-linecap: round;
  stroke-dasharray: 14 226;
  animation: light-run 4.5s linear infinite;
}
.cv-flow .edge-character .vue-flow__edge-interaction { stroke: theme("colors.blush.100") !important; }
.cv-flow .edge-subject .vue-flow__edge-interaction { stroke: theme("colors.blue.100") !important; }
.cv-flow .edge-material .vue-flow__edge-interaction { stroke: theme("colors.emerald.100") !important; }
.cv-flow .cv-node { animation: appear 0.7s ease-out backwards; }

/* 正在拍的镜头：像显影一样有光扫过 */
.cv-developing {
  position: absolute; inset: 0; pointer-events: none;
  background: linear-gradient(to bottom, transparent, rgba(231, 215, 179, 0.28), transparent);
  animation: develop 2.4s ease-in-out infinite;
}
@media (prefers-reduced-motion: reduce) {
  .cv-flow .vue-flow__edge-interaction { stroke-opacity: 0 !important; }
  .cv-developing { display: none; }
}
</style>
