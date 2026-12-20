import { defineStore } from "pinia";
import { ref } from "vue";
import {
  createProject,
  setProjectProducts,
  refreshProjectProducts,
  extractApiError,
  fetchProject,
  fetchWebOptions,
  listProjects,
  recomposeProject,
  reshootProjectClip,
  makeFrameOptions,
  pickFrameOption,
  resumeProject,
  reviewProjectClip,
  scoreProject,
  selectProjectPlan,
  startProjectGeneration,
  updateProjectShot,
  editShotScript,
  selectClipVersion,
} from "@/api/webApi";
import type {
  CreateProjectPayload,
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
      error.value = extractApiError(err, "加载写作选项失败");
      return null;
    }
  }

  async function loadProjects(): Promise<void> {
    loading.value = true;
    error.value = null;
    try {
      projects.value = await listProjects();
    } catch (err) {
      error.value = extractApiError(err, "加载项目列表失败");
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
      if (sequence === loadSequence) error.value = extractApiError(err, "加载项目详情失败");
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
      progressMessage.value = "正在启动写稿...";
      return detail;
    } catch (err) {
      error.value = extractApiError(err, "创建项目失败");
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
      notice.value = `已选用方案 ${choice}，分镜已就绪`;
      return true;
    } catch (err) {
      error.value = extractApiError(err, "选择方案失败");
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
      notice.value = ids ? "项目商品已保存" : "已同步商品，已拍好的镜头不会自动重拍";
      return true;
    } catch (err) {
      error.value = extractApiError(err, "更新项目商品失败");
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
      notice.value = `第 ${index + 1} 段分镜已保存`;
      return true;
    } catch (err) {
      error.value = extractApiError(err, "保存分镜失败");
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
        ? `第 ${index + 1} 段已保存`
        : `第 ${index + 1} 段没有改动`;
      return true;
    } catch (err) {
      error.value = extractApiError(err, "保存失败");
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
      progressMessage.value = "正在启动片段生成...";
      return true;
    } catch (err) {
      error.value = extractApiError(err, "启动生成失败");
      return false;
    } finally {
      submitting.value = false;
    }
  }

  async function reviewClip(index: number, payload: ReviewClipPayload): Promise<boolean> {
    if (!currentProject.value) return false;
    submitting.value = true;
    error.value = null;
    notice.value = null;
    try {
      const res = await reviewProjectClip(currentProject.value.id, index, payload);
      currentProject.value.status = res.status as WebProjectStatus;
      if (payload.action === "regenerate") {
        const n = payload.candidates ?? 1;
        progressMessage.value = n > 1 ? `正在为第 ${index + 1} 段生成 ${n} 个候选...` : `正在重新生成第 ${index + 1} 段...`;
      } else if (payload.action === "continue") {
        progressMessage.value =
          res.status === "postprod" ? "所有片段已锁定，正在后期合成..." : `正在生成下一段...`;
      } else {
        progressMessage.value = "已取消当前生成";
      }
      return true;
    } catch (err) {
      error.value = extractApiError(err, "提交审核失败");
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
      currentProject.value = await selectClipVersion(currentProject.value.id, index, version);
      return true;
    } catch (err) {
      error.value = extractApiError(err, "切换版本失败");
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
      const res = await reshootProjectClip(currentProject.value.id, index, payload);
      currentProject.value.status = res.status as WebProjectStatus;
      const n = payload.candidates ?? 1;
      progressMessage.value = `正在重拍第 ${index + 1} 段${n > 1 ? `（${n} 版）` : ""}...`;
      return true;
    } catch (err) {
      error.value = extractApiError(err, "重拍失败");
      return false;
    } finally {
      submitting.value = false;
    }
  }

  /** 先出几张首帧，挑一张再拍视频 */
  async function makeFrames(index: number, n: number, note = ""): Promise<boolean> {
    if (!currentProject.value) return false;
    submitting.value = true;
    error.value = null;
    notice.value = null;
    try {
      const shot = currentProject.value.shots[index];
      const estimate = n * ((shot.frame_unit_cost_cny ?? 0) + (shot.frame_review_unit_cny ?? 0));
      const res = await makeFrameOptions(currentProject.value.id, index, {
        n, note, estimated_cost_cny: Number(estimate.toFixed(2)),
      });
      currentProject.value.status = res.status as WebProjectStatus;
      progressMessage.value = `正在给第 ${index + 1} 段出 ${n} 张首帧...`;
      return true;
    } catch (err) {
      error.value = extractApiError(err, "出首帧失败");
      return false;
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
      await pickFrameOption(currentProject.value.id, index, n, option?.candidate_id);
      await loadProject(currentProject.value.id, true);
      return true;
    } catch (err) {
      error.value = extractApiError(err, "挑首帧失败");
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
      progressMessage.value = "正在重新合成成片...";
      return true;
    } catch (err) {
      error.value = extractApiError(err, "重新合成失败");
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
      progressMessage.value = `已从第 ${res.resume_index + 1} 段续跑...`;
      notice.value = `已触发续跑（第 ${res.resume_index + 1} 段）`;
      return true;
    } catch (err) {
      error.value = extractApiError(err, "续跑失败");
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
      notice.value = res.message || `已提交评分：${score} 分`;
      await loadProject(currentProject.value.id, true);
      return res;
    } catch (err) {
      error.value = extractApiError(err, "提交评分失败");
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
    saveShot,
    editScript,
    startGenerate,
    reviewClip,
    selectVersion,
    reshootClip,
    makeFrames,
    pickFrame,
    recompose,
    resume,
    submitScore,
    applyEvent,
    resetCurrentProject,
  };
});
