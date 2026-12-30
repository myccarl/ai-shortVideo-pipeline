import { tx } from "@/i18n";
import { defineStore } from "pinia";
import { ref } from "vue";
import {
  createProject,
  setProjectProducts,
  refreshProjectCharacter,
  refreshProjectProducts,
  setDraftMode as putDraftMode,
  removeProjectMaterial,
  saveMaterial,
  useProjectMaterial,
  extractApiError,
  fetchProject,
  fetchWebOptions,
  listProjects,
  recomposeProject,
  reshootProjectClip,
  composeFrame as composeFrameImage,
  keepFrameAsMaterial,
  editFrame as editFrameImage,
  grabFrame as grabVideoFrame,
  makeFrameOptions,
  pickFrameOption,
  presentCandidates,
  resumeProject,
  reviewProjectClip,
  scoreProject,
  selectProjectPlan,
  startProjectGeneration,
  updateProjectShot,
  editShotScript,
  selectClipVersion,
} from "@/api/webApi";
import { filesToPayload } from "@/api/ecomApi";
import type {
  CreateProjectPayload,
  MaterialDraft,
  MaterialKind,
  PictureRef,
  ReshootClipPayload,
  ReviewClipPayload,
  ScoreResponse,
  UpdateShotPayload,
  EditScriptPayload,
  WebOptionsResponse,
  WebProjectDetail,
  WebProjectEvent,
  WebProjectStatus,
  WebProjectSummary,
} from "@/types/web";

const REFRESH_TRIGGER_STATUSES = new Set<string>([
  "planned",
  "storyboard_ready",
  "reviewing",
  "completed",
  "failed",
  "cancelled",
  "interrupted",
]);

export const useWebProjectStore = defineStore("webProject", () => {
  const options = ref<WebOptionsResponse | null>(null);
  const projects = ref<WebProjectSummary[]>([]);
  const currentProject = ref<WebProjectDetail | null>(null);

  const loading = ref(false);
  const submitting = ref(false);
  const error = ref<string | null>(null);
  const notice = ref<string | null>(null);

  const lastEventId = ref(0);
  const progressPercent = ref(0);
  const progressMessage = ref("");

  let refreshTimer: ReturnType<typeof setTimeout> | null = null;

  function clearFeedback(): void {
    error.value = null;
    notice.value = null;
  }

  async function loadOptions(force = false): Promise<WebOptionsResponse | null> {
    if (options.value && !force) return options.value;
    try {
      options.value = await fetchWebOptions();
      return options.value;
    } catch (err) {
      error.value = extractApiError(err, tx("加载写作选项失败"));
      return null;
    }
  }

  async function loadProjects(): Promise<void> {
    loading.value = true;
    error.value = null;
    try {
      projects.value = await listProjects();
    } catch (err) {
      error.value = extractApiError(err, tx("加载项目列表失败"));
    } finally {
      loading.value = false;
    }
  }

  let loadSequence = 0;
  async function loadProject(projectId: string, silent = false): Promise<WebProjectDetail | null> {
    const sequence = ++loadSequence;
    if (!silent) {
      loading.value = true;
      error.value = null;
    }
    try {
      const detail = await fetchProject(projectId);
      if (sequence !== loadSequence) return null;
      currentProject.value = detail;
      const maxId = detail.events.reduce((acc, ev) => Math.max(acc, Number(ev.id || 0)), 0);
      if (maxId > lastEventId.value) {
        lastEventId.value = maxId;
      }
      // Restore latest progress from events if available
      const latestProgress = [...detail.events].reverse().find((e) => e.type === "progress");
      if (latestProgress) {
        progressPercent.value = Number(latestProgress.payload.progress ?? progressPercent.value);
        progressMessage.value = String(latestProgress.payload.message ?? "");
      } else if (detail.status === "completed") {
        progressPercent.value = 100;
      }
      return detail;
    } catch (err) {
      if (sequence === loadSequence) error.value = extractApiError(err, tx("加载项目详情失败"));
      return null;
    } finally {
      if (!silent) loading.value = false;
    }
  }

  async function createNewProject(payload: CreateProjectPayload): Promise<WebProjectDetail | null> {
    submitting.value = true;
    error.value = null;
    try {
      const detail = await createProject(payload);
      currentProject.value = detail;
      lastEventId.value = detail.events.reduce((acc, ev) => Math.max(acc, Number(ev.id || 0)), 0);
      progressPercent.value = 5;
      progressMessage.value = tx("正在启动写稿...");
      return detail;
    } catch (err) {
      error.value = extractApiError(err, tx("创建项目失败"));
      return null;
    } finally {
      submitting.value = false;
    }
  }

  async function selectPlan(choice: number): Promise<boolean> {
    if (!currentProject.value) return false;
    submitting.value = true;
    error.value = null;
    notice.value = null;
    try {
      const detail = await selectProjectPlan(currentProject.value.id, choice);
      currentProject.value = detail;
      notice.value = tx("已选用方案 {0}，分镜已就绪", [choice]);
      return true;
    } catch (err) {
      error.value = extractApiError(err, tx("选择方案失败"));
      return false;
    } finally {
      submitting.value = false;
    }
  }

  async function saveProducts(ids?: string[]): Promise<boolean> {
    const id = currentProject.value?.id;
    if (!id || submitting.value) return false;
    submitting.value = true;
    clearFeedback();
    try {
      const detail = ids ? await setProjectProducts(id, ids) : await refreshProjectProducts(id);
      if (currentProject.value?.id !== id) return false;
      currentProject.value = detail;
      notice.value = ids ? tx("项目商品已保存") : tx("已同步商品，已拍好的镜头不会自动重拍");
      return true;
    } catch (err) {
      error.value = extractApiError(err, tx("更新项目商品失败"));
      return false;
    } finally {
      submitting.value = false;
    }
  }

  /** 新建 / 修改场景或道具并放进项目，返回素材 id；失败返回 null */
  async function saveMaterialDraft(draft: MaterialDraft): Promise<string | null> {
    const project = currentProject.value?.id;
    if (!project || submitting.value) return null;
    submitting.value = true;
    clearFeedback();
    try {
      let id = draft.id;
      if (!id || draft.text || draft.files.length) {
        const images = await filesToPayload(draft.files);
        id = (await saveMaterial(id, { ...(id ? {} : { kind: draft.kind }), ...draft.text, images })).id;
      }
      const detail = await useProjectMaterial(project, id, draft.shots);
      if (currentProject.value?.id !== project) return null;
      currentProject.value = detail;
      notice.value = detail.shots.some((s) => s.subject_stale?.includes(id))
        ? tx("已保存。用到它的已拍镜头标成了待更新，重拍前会先报价")
        : tx("已保存");
      return id;
    } catch (err) {
      error.value = extractApiError(err, tx("保存失败"));
      return null;
    } finally {
      submitting.value = false;
    }
  }

  async function removeMaterial(materialId: string): Promise<boolean> {
    const project = currentProject.value?.id;
    if (!project || submitting.value) return false;
    submitting.value = true;
    clearFeedback();
    try {
      const detail = await removeProjectMaterial(project, materialId);
      if (currentProject.value?.id !== project) return false;
      currentProject.value = detail;
      return true;
    } catch (err) {
      error.value = extractApiError(err, tx("移除失败"));
      return false;
    } finally {
      submitting.value = false;
    }
  }

  /** 开拍前选：整片先拍样片，还是直接拍。不花钱 */
  async function setDraftMode(enabled: boolean): Promise<void> {
    const id = currentProject.value?.id;
    if (!id || submitting.value) return;
    submitting.value = true;
    clearFeedback();
    try {
      const detail = await putDraftMode(id, enabled);
      if (currentProject.value?.id === id) currentProject.value = detail;
    } catch (err) {
      error.value = extractApiError(err, tx("没能切换，请重试"));
    } finally {
      submitting.value = false;
    }
  }

  async function syncCharacter(): Promise<boolean> {
    const id = currentProject.value?.id;
    if (!id || submitting.value) return false;
    submitting.value = true;
    clearFeedback();
    try {
      const detail = await refreshProjectCharacter(id);
      if (currentProject.value?.id !== id) return false;
      currentProject.value = detail;
      notice.value = tx("接下来的镜头会用新定妆照，已拍好的镜头不会自动重拍");
      return true;
    } catch (err) {
      error.value = extractApiError(err, tx("更新角色失败"));
      return false;
    } finally {
      submitting.value = false;
    }
  }

  async function saveShot(index: number, payload: UpdateShotPayload): Promise<boolean> {
    if (!currentProject.value) return false;
    submitting.value = true;
    error.value = null;
    notice.value = null;
    try {
      const res = await updateProjectShot(currentProject.value.id, index, payload);
      currentProject.value = res.project;
      notice.value = tx("第 {0} 段分镜已保存", [index + 1]);
      return true;
    } catch (err) {
      error.value = extractApiError(err, tx("保存分镜失败"));
      return false;
    } finally {
      submitting.value = false;
    }
  }

  /** 成片之后改一句：只保存文字，要重做的部分在更新清单里报价 */
  async function editScript(index: number, payload: EditScriptPayload): Promise<boolean> {
    if (!currentProject.value) return false;
    submitting.value = true;
    error.value = null;
    notice.value = null;
    try {
      const res = await editShotScript(currentProject.value.id, index, payload);
      currentProject.value = res.project;
      notice.value = res.changed
        ? tx("第 {0} 段已保存", [index + 1])
        : tx("第 {0} 段没有改动", [index + 1]);
      return true;
    } catch (err) {
      error.value = extractApiError(err, tx("保存失败"));
      return false;
    } finally {
      submitting.value = false;
    }
  }

  async function startGenerate(): Promise<boolean> {
    if (!currentProject.value) return false;
    submitting.value = true;
    error.value = null;
    notice.value = null;
    try {
      await startProjectGeneration(currentProject.value.id, {
        frame_picks: currentProject.value.shots.map(s => s.frame_pick ?? 0),
        estimated_total_cny: currentProject.value.cost?.estimated_total_cny,
      });
      currentProject.value.status = "generating";
      progressMessage.value = tx("正在启动片段生成...");
      return true;
    } catch (err) {
      error.value = extractApiError(err, tx("启动生成失败"));
      return false;
    } finally {
      submitting.value = false;
    }
  }

  // Keep the promise, so even an immediate keyboard choice refers to the rendered list.
  const views = new Map<string, { order: number[]; id: Promise<string | undefined> }>();
  function present(index: number, stage: "frame" | "video", order: number[]) {
    const p = currentProject.value;
    if (!p?.shots[index]?.selection_tracking || !order.length) return;
    const key = p.id + ":" + stage + ":" + index;
    const id = presentCandidates(p.id, index, stage, order).catch(() => {
      if (currentProject.value?.id === p.id) notice.value = tx("展示记录保存失败，本次选择不会计入一致率。");
      return undefined;
    });
    views.set(key, { order, id });
    if (stage === "video" && order.length > 1) views.set(key + ":compare", { order, id });
  }

  function presentation(index: number, stage: "frame" | "video", n: number, comparison = false) {
    const key = currentProject.value?.id + ":" + stage + ":" + index;
    const view = views.get(comparison ? key + ":compare" : key);
    return view && (!n || view.order.includes(n)) ? view.id : undefined;
  }

  async function reviewClip(index: number, payload: ReviewClipPayload): Promise<boolean> {
    if (!currentProject.value) return false;
    submitting.value = true;
    error.value = null;
    notice.value = null;
    try {
      const project = currentProject.value;
      const version = project.shots[index]?.current_version;
      if (payload.action === "continue" && version && project.shots[index]?.selection_tracking) {
        payload = { ...payload, expected_version: version, presentation_id: await presentation(index, "video", version, true) };
      }
      const extra = project.cost?.continue_extra_cny;
      if (payload.action === "continue" && extra) payload = { ...payload, max_cost_cny: extra }; // 按钮上写明的数
      const res = await reviewProjectClip(project.id, index, payload);
      if (currentProject.value?.id !== project.id) return false;
      currentProject.value.status = res.status as WebProjectStatus;
      if (payload.action === "regenerate") {
        const n = payload.candidates ?? 1;
        progressMessage.value = n > 1 ? tx("正在为第 {0} 段生成 {1} 个候选...", [index + 1, n]) : tx("正在重新生成第 {0} 段...", [index + 1]);
      } else if (payload.action === "continue") {
        progressMessage.value =
          res.status === "postprod" ? tx("所有片段已锁定，正在后期合成...") : tx("正在生成下一段...");
      } else {
        progressMessage.value = tx("已取消当前生成");
      }
      return true;
    } catch (err) {
      error.value = extractApiError(err, tx("提交审核失败"));
      return false;
    } finally {
      submitting.value = false;
    }
  }

  async function selectVersion(index: number, version: number): Promise<boolean> {
    if (!currentProject.value) return false;
    submitting.value = true;
    error.value = null;
    try {
      const projectId = currentProject.value.id;
      const view = await presentation(index, "video", version);
      const result = await selectClipVersion(projectId, index, version, view);
      if (currentProject.value?.id !== projectId) return false;
      ++loadSequence;
      currentProject.value = result;
      return true;
    } catch (err) {
      error.value = extractApiError(err, tx("切换版本失败"));
      return false;
    } finally {
      submitting.value = false;
    }
  }

  /** 已通过的镜头单独重拍；新版本出来后在并排对比里挑 */
  async function reshootClip(index: number, payload: ReshootClipPayload): Promise<boolean> {
    if (!currentProject.value) return false;
    submitting.value = true;
    error.value = null;
    notice.value = null;
    try {
      const projectId = currentProject.value.id;
      const res = await reshootProjectClip(projectId, index, payload);
      if (currentProject.value?.id !== projectId) return false;
      currentProject.value.status = res.status as WebProjectStatus;
      const n = payload.candidates ?? 1;
      progressMessage.value = tx("正在重拍第 {0} 段{1}...", [index + 1, n > 1 ? tx("（{0} 版）", [n]) : ""]);
      return true;
    } catch (err) {
      error.value = extractApiError(err, tx("重拍失败"));
      return false;
    } finally {
      submitting.value = false;
    }
  }

  /** 先出几张首帧，挑一张再拍视频 */
  async function makeFrames(index: number, n: number, note = "", blind?: boolean, extra?: number): Promise<boolean> {
    if (!currentProject.value) return false;
    submitting.value = true;
    error.value = null;
    notice.value = null;
    try {
      const shot = currentProject.value.shots[index];
      const estimate = n * ((shot.frame_unit_cost_cny ?? 0) + (shot.frame_review_unit_cny ?? 0));
      const res = await makeFrameOptions(currentProject.value.id, index, {
        n, note, blind, ...(extra ? { extra_max_cny: extra } : {}), estimated_cost_cny: Number(estimate.toFixed(2)),
      });
      currentProject.value.status = res.status as WebProjectStatus;
      progressMessage.value = tx("正在给第 {0} 段出 {1} 张首帧...", [index + 1, n]);
      return true;
    } catch (err) {
      error.value = extractApiError(err, tx("出首帧失败"));
      return false;
    } finally {
      submitting.value = false;
    }
  }

  /** 截一帧放进镜头 index 的首帧里，返回它的编号 */
  async function grabFrame(index: number, payload: { shot: number; version: number; time_sec: number }): Promise<number | null> {
    const project = currentProject.value?.id;
    if (!project || submitting.value) return null;
    submitting.value = true;
    clearFeedback();
    try {
      const res = await grabVideoFrame(project, index, payload);
      if (currentProject.value?.id !== project) return null;
      currentProject.value = res.project;
      return res.n;
    } catch (err) {
      error.value = extractApiError(err, tx("截帧失败"));
      return null;
    } finally {
      submitting.value = false;
    }
  }

  async function editFrame(index: number, n: number, note: string): Promise<boolean> {
    const project = currentProject.value;
    if (!project || submitting.value) return false;
    submitting.value = true;
    clearFeedback();
    try {
      const res = await editFrameImage(project.id, index, n, note, project.shots[index]?.frame_unit_cost_cny ?? 0);
      if (currentProject.value?.id === project.id) currentProject.value.status = res.status as WebProjectStatus;
      progressMessage.value = tx("正在改第 {0} 段的首帧...", [index + 1]);
      return true;
    } catch (err) {
      error.value = extractApiError(err, tx("改图失败"));
      return false;
    } finally {
      submitting.value = false;
    }
  }

  async function composeFrame(index: number, refs: PictureRef[], note: string): Promise<boolean> {
    const project = currentProject.value;
    if (!project || submitting.value) return false;
    submitting.value = true;
    clearFeedback();
    try {
      const res = await composeFrameImage(project.id, index, refs, note, project.frame_compose?.cost_cny ?? 0);
      if (currentProject.value?.id === project.id) currentProject.value.status = res.status as WebProjectStatus;
      progressMessage.value = tx("正在合成第 {0} 段的首帧...", [index + 1]);
      return true;
    } catch (err) {
      error.value = extractApiError(err, tx("合成失败"));
      return false;
    } finally {
      submitting.value = false;
    }
  }

  /** 存成素材；返回有没有放上画布，null = 没存成 */
  async function keepFrame(index: number, n: number, kind: MaterialKind, title: string): Promise<boolean | null> {
    const project = currentProject.value?.id;
    if (!project || submitting.value) return null;
    submitting.value = true;
    clearFeedback();
    try {
      const res = await keepFrameAsMaterial(project, index, n, kind, title);
      if (currentProject.value?.id === project) currentProject.value = res.project;
      return res.on_canvas;
    } catch (err) {
      error.value = extractApiError(err, tx("没能存成素材"));
      return null;
    } finally {
      submitting.value = false;
    }
  }

  async function pickFrame(index: number, n: number): Promise<boolean> {
    if (!currentProject.value) return false;
    submitting.value = true;
    error.value = null;
    try {
      const option = currentProject.value.shots[index]?.frame_options?.find(o => o.n === n);
      const projectId = currentProject.value.id;
      await pickFrameOption(projectId, index, n, option?.candidate_id, await presentation(index, "frame", n));
      if (currentProject.value?.id !== projectId) return false;
      await loadProject(currentProject.value.id, true);
      return true;
    } catch (err) {
      error.value = extractApiError(err, tx("挑首帧失败"));
      return false;
    } finally {
      submitting.value = false;
    }
  }

  /** 成片之后换了镜头版本，按当前版本重新合成 */
  async function recompose(): Promise<boolean> {
    if (!currentProject.value) return false;
    submitting.value = true;
    error.value = null;
    notice.value = null;
    try {
      const res = await recomposeProject(currentProject.value.id);
      currentProject.value.status = res.status as WebProjectStatus;
      progressMessage.value = tx("正在重新合成成片...");
      return true;
    } catch (err) {
      error.value = extractApiError(err, tx("重新合成失败"));
      return false;
    } finally {
      submitting.value = false;
    }
  }

  async function resume(): Promise<boolean> {
    if (!currentProject.value) return false;
    submitting.value = true;
    error.value = null;
    notice.value = null;
    try {
      const res = await resumeProject(currentProject.value.id);
      currentProject.value.status = res.status as WebProjectStatus;
      if (res.status === "reviewing") {
        // the shot was filmed before the interruption: nothing runs, it waits for a decision
        await loadProject(currentProject.value.id, true);
        notice.value = tx("第 {0} 段已经拍好，请确认后继续", [res.resume_index + 1]);
        return true;
      }
      progressMessage.value = tx("已从第 {0} 段续跑...", [res.resume_index + 1]);
      notice.value = tx("已触发续跑（第 {0} 段）", [res.resume_index + 1]);
      return true;
    } catch (err) {
      error.value = extractApiError(err, tx("续跑失败"));
      return false;
    } finally {
      submitting.value = false;
    }
  }

  async function submitScore(score: number): Promise<ScoreResponse | null> {
    if (!currentProject.value) return null;
    submitting.value = true;
    error.value = null;
    notice.value = null;
    try {
      const res = await scoreProject(currentProject.value.id, score);
      notice.value = res.message || tx("已提交评分：{0} 分", [score]);
      await loadProject(currentProject.value.id, true);
      return res;
    } catch (err) {
      error.value = extractApiError(err, tx("提交评分失败"));
      return null;
    } finally {
      submitting.value = false;
    }
  }

  function scheduleSilentRefresh(projectId: string): void {
    if (refreshTimer !== null) clearTimeout(refreshTimer);
    refreshTimer = setTimeout(() => {
      refreshTimer = null;
      if (currentProject.value?.id === projectId) {
        void loadProject(projectId, true);
      }
    }, 150);
  }

  function applyEvent(ev: WebProjectEvent): void {
    if (!currentProject.value || currentProject.value.id !== ev.project_id) return;

    const evId = Number(ev.id || 0);
    if (evId > 0) {
      const exists = currentProject.value.events.some((item) => item.id === evId);
      if (exists || evId <= lastEventId.value) return;
      if (evId > lastEventId.value) {
        lastEventId.value = evId;
      }
    }

    currentProject.value.events.push(ev);

    if (ev.type === "progress") {
      if (typeof ev.payload.progress === "number") {
        progressPercent.value = ev.payload.progress;
      }
      if (typeof ev.payload.message === "string" && ev.payload.message) {
        progressMessage.value = ev.payload.message;
      }
      if (ev.payload.message === "首帧评分中") scheduleSilentRefresh(ev.project_id);
      const nextStatus = typeof ev.payload.status === "string" ? ev.payload.status : "";
      if (nextStatus && REFRESH_TRIGGER_STATUSES.has(nextStatus)) {
        currentProject.value.status = nextStatus as WebProjectStatus;
        scheduleSilentRefresh(ev.project_id);
      }
    } else if (ev.type === "status") {
      const nextStatus = typeof ev.payload.status === "string" ? ev.payload.status : "";
      if (nextStatus) {
        currentProject.value.status = nextStatus as WebProjectStatus;
        if (typeof ev.payload.message === "string" && ev.payload.message) {
          progressMessage.value = ev.payload.message;
        }
        if (REFRESH_TRIGGER_STATUSES.has(nextStatus)) {
          scheduleSilentRefresh(ev.project_id);
        }
      }
    } else if (ev.type === "file") {
      scheduleSilentRefresh(ev.project_id);
    }
  }

  function resetCurrentProject(): void {
    views.clear();
    ++loadSequence;
    if (refreshTimer !== null) {
      clearTimeout(refreshTimer);
      refreshTimer = null;
    }
    currentProject.value = null;
    lastEventId.value = 0;
    progressPercent.value = 0;
    progressMessage.value = "";
    error.value = null;
    notice.value = null;
  }

  return {
    options,
    projects,
    currentProject,
    loading,
    submitting,
    error,
    notice,
    lastEventId,
    progressPercent,
    progressMessage,
    clearFeedback,
    loadOptions,
    loadProjects,
    loadProject,
    createNewProject,
    selectPlan,
    saveProducts,
    saveMaterialDraft,
    removeMaterial,
    setDraftMode,
    syncCharacter,
    saveShot,
    editScript,
    startGenerate,
    reviewClip,
    selectVersion,
    reshootClip,
    makeFrames,
    grabFrame,
    editFrame,
    composeFrame,
    keepFrame,
    present,
    pickFrame,
    recompose,
    resume,
    submitScore,
    applyEvent,
    resetCurrentProject,
  };
});
