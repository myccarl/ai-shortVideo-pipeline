import { locale, tx, txServer } from "@/i18n";
import axios from "axios";
import client from "./client";
import type { EcomImagePayload } from "@/types/ecom";
import type {
  MaterialKind,
  PictureRef,
  WebMaterial,
  CharacterAssetItem,
  CharacterInput,
  CharacterLibraryItem,
  CharacterLibraryResponse,
  CostEstimateResponse,
  CreateProjectPayload,
  TurnaroundResponse,
  FinalPlan,
  PartPlan,
  RefreshPlan,
  ReshootClipPayload,
  ReviewClipPayload,
  ScoreResponse,
  UpdateShotPayload,
  EditScriptPayload,
  WebOptionsResponse,
  WebProjectDetail,
  WebProjectSummary,
  WebShot,
  TakeQuote,
} from "@/types/web";

import { authHeaders, getWebToken, setWebToken } from "./token";
import { demoAssetUrl } from "@/demo/mode";

export { authHeaders, getWebToken, setWebToken };

function backendOrigin(): string {
  const base = (import.meta.env.VITE_BACKEND_BASE || "").trim();
  return base.replace(/\/+$/, "");
}

export function buildAuthorizedAssetUrl(url: string): string {
  if (!url) return "";
  const demo = demoAssetUrl(url);
  if (demo !== null) return demo;
  const full = url.startsWith("http") ? url : `${backendOrigin()}${url}`;
  const token = getWebToken();
  if (!token) return full;
  const sep = full.includes("?") ? "&" : "?";
  return `${full}${sep}token=${encodeURIComponent(token)}`;
}

export function buildEventsStreamUrl(projectId: string, after?: number): string {
  const params = new URLSearchParams();
  if (after && after > 0) {
    params.set("after", String(after));
  }
  const token = getWebToken();
  if (token) {
    params.set("token", token);
  }
  const qs = params.toString();
  const base = `${backendOrigin()}/api/v1/web/projects/${encodeURIComponent(projectId)}/events`;
  return qs ? `${base}?${qs}` : base;
}

export function extractApiError(err: unknown, fallback = tx("请求失败，请稍后重试")): string {
  if (axios.isAxiosError(err)) {
    const data = err.response?.data;
    const detail = typeof data?.detail === "string" ? data.detail : data?.message;
    const status = err.response?.status;
    if (locale === "ru") {
      if (err.code === "ECONNABORTED" || err.code === "ETIMEDOUT") return tx("请求超时，请稍后重试。");
      if (err.code === "ERR_NETWORK") return tx("连接失败，请检查网络后重试。");
      if (status === 404 && (!detail || /not found/i.test(detail))) return tx("未找到所请求的内容");
      if (detail === "Forbidden") return tx("访问被拒绝");
      if (detail === "Unauthorized") return tx("请先登录");
      if (detail === "Internal Server Error") return fallback;
    }
    if (typeof detail === "string" && detail) return txServer(detail);
    if (status === 401) return tx("请先登录");
    if (status === 409) return tx("当前有其他任务正在运行，请稍后再试");
    return locale === "ru" ? fallback : err.message || fallback;
  }
  if (err instanceof Error) return txServer(err.message);
  return fallback;
}

export async function fetchWebOptions(): Promise<WebOptionsResponse> {
  const resp = await client.get<WebOptionsResponse>("/api/v1/web/options", {
    headers: authHeaders(),
  });
  return resp.data;
}

export async function listProjects(limit = 50): Promise<WebProjectSummary[]> {
  const resp = await client.get<{ items: WebProjectSummary[] }>("/api/v1/web/projects", {
    params: { limit },
    headers: authHeaders(),
  });
  return resp.data.items;
}

export function productImageUrl(id: string, version: string): string {
  // 场景和道具的编号以 m_ 开头，存在素材库里
  const base = id.startsWith("m_") ? "/api/v1/web/materials" : "/api/v1/web/ecom/products";
  return buildAuthorizedAssetUrl(`${base}/${encodeURIComponent(id)}/images/0?v=${encodeURIComponent(version)}`);
}

const MATERIALS = "/api/v1/web/materials";
export async function listMaterials(): Promise<WebMaterial[]> {
  return (await client.get<{ materials: WebMaterial[] }>(MATERIALS, { headers: authHeaders() })).data.materials;
}

export async function saveMaterial(
  id: string | undefined, payload: { kind?: MaterialKind; title?: string; appearance?: string; images: EcomImagePayload[] },
): Promise<WebMaterial> {
  const options = { headers: authHeaders(), timeout: 120_000 };
  return id
    ? (await client.patch<WebMaterial>(`${MATERIALS}/${encodeURIComponent(id)}`, payload, options)).data
    : (await client.post<WebMaterial>(MATERIALS, payload, options)).data;
}

export async function deleteMaterial(id: string): Promise<void> {
  await client.delete(`${MATERIALS}/${encodeURIComponent(id)}`, { headers: authHeaders() });
}

const projectMaterial = (project: string, id: string): string =>
  `/api/v1/web/projects/${encodeURIComponent(project)}/materials/${encodeURIComponent(id)}`;

/** 把素材放进项目（已在项目里就取最新内容），并选定用它的镜头；不花钱 */
export async function useProjectMaterial(project: string, id: string, shots?: number[]): Promise<WebProjectDetail> {
  return (await client.put<WebProjectDetail>(projectMaterial(project, id), { shots: shots ?? null }, { headers: authHeaders() })).data;
}

export async function removeProjectMaterial(project: string, id: string): Promise<WebProjectDetail> {
  return (await client.delete<WebProjectDetail>(projectMaterial(project, id), { headers: authHeaders() })).data;
}

export async function setProjectProducts(id: string, ids: string[]): Promise<WebProjectDetail> {
  const url = `/api/v1/web/projects/${encodeURIComponent(id)}/products`;
  return (await client.put<WebProjectDetail>(url, { product_ids: ids }, { headers: authHeaders() })).data;
}

export async function refreshProjectProducts(id: string): Promise<WebProjectDetail> {
  const url = `/api/v1/web/projects/${encodeURIComponent(id)}/products/refresh`;
  return (await client.post<WebProjectDetail>(url, null, { headers: authHeaders() })).data;
}

export function projectCharacterUrl(id: string, look: "used" | "latest", version: string): string {
  return buildAuthorizedAssetUrl(
    `/api/v1/web/projects/${encodeURIComponent(id)}/character/image?look=${look}&v=${encodeURIComponent(version)}`,
  );
}

/** 之后的拍摄改用角色库里的新定妆照；不花钱，也不重拍已有镜头 */
export async function refreshProjectCharacter(id: string): Promise<WebProjectDetail> {
  const url = `/api/v1/web/projects/${encodeURIComponent(id)}/character/refresh`;
  return (await client.post<WebProjectDetail>(url, null, { headers: authHeaders() })).data;
}

export async function createProject(payload: CreateProjectPayload): Promise<WebProjectDetail> {
  const resp = await client.post<WebProjectDetail>("/api/v1/web/projects", payload, {
    headers: authHeaders(),
    timeout: 30_000,
  });
  return resp.data;
}

export async function fetchProject(projectId: string): Promise<WebProjectDetail> {
  const resp = await client.get<WebProjectDetail>(
    `/api/v1/web/projects/${encodeURIComponent(projectId)}`,
    { headers: authHeaders() },
  );
  return resp.data;
}

export async function selectProjectPlan(projectId: string, choice: number): Promise<WebProjectDetail> {
  const resp = await client.post<WebProjectDetail>(
    `/api/v1/web/projects/${encodeURIComponent(projectId)}/plans/${choice}/select`,
    {},
    {
      headers: authHeaders(),
      timeout: 120_000,
    },
  );
  return resp.data;
}

export async function updateProjectShot(
  projectId: string,
  index: number,
  payload: UpdateShotPayload,
): Promise<{ shot: WebShot; project: WebProjectDetail }> {
  const resp = await client.patch<{ shot: WebShot; project: WebProjectDetail }>(
    `/api/v1/web/projects/${encodeURIComponent(projectId)}/shots/${index}`,
    payload,
    { headers: authHeaders() },
  );
  return resp.data;
}

export async function editShotScript(
  projectId: string,
  index: number,
  payload: EditScriptPayload,
): Promise<{ changed: boolean; shot: WebShot; project: WebProjectDetail }> {
  const resp = await client.patch<{ changed: boolean; shot: WebShot; project: WebProjectDetail }>(
    `/api/v1/web/projects/${encodeURIComponent(projectId)}/shots/${index}/script`,
    payload,
    { headers: authHeaders() },
  );
  return resp.data;
}

export async function startProjectGeneration(
  projectId: string,
  confirmation?: { frame_picks: number[]; estimated_total_cny?: number },
): Promise<{ project_id: string; status: string }> {
  const resp = await client.post<{ project_id: string; status: string }>(
    `/api/v1/web/projects/${encodeURIComponent(projectId)}/generate`,
    confirmation ?? {},
    { headers: authHeaders() },
  );
  return resp.data;
}

export async function reviewProjectClip(
  projectId: string,
  index: number,
  payload: ReviewClipPayload,
): Promise<{ project_id: string; index: number; action: string; status: string }> {
  const resp = await client.post<{
    project_id: string;
    index: number;
    action: string;
    status: string;
  }>(
    `/api/v1/web/projects/${encodeURIComponent(projectId)}/clips/${index}/review`,
    payload,
    { headers: authHeaders() },
  );
  return resp.data;
}

export async function resumeProject(
  projectId: string,
): Promise<{ project_id: string; status: string; resume_index: number }> {
  const resp = await client.post<{ project_id: string; status: string; resume_index: number }>(
    `/api/v1/web/projects/${encodeURIComponent(projectId)}/resume`,
    {},
    { headers: authHeaders() },
  );
  return resp.data;
}

export async function scoreProject(projectId: string, score: number): Promise<ScoreResponse> {
  const resp = await client.post<ScoreResponse>(
    `/api/v1/web/projects/${encodeURIComponent(projectId)}/score`,
    { score },
    { headers: authHeaders() },
  );
  return resp.data;
}

// ── Round W2 ──

export async function quoteTakes(projectId: string, index: number, payload: {
  action: "regenerate" | "reshoot"; note: string; candidates: number; blind?: boolean; retries_per_take: number; rechain: boolean; draft?: boolean;
}) {
  const url = `/api/v1/web/projects/${encodeURIComponent(projectId)}/clips/${index}/take-quote`;
  return (await client.post<TakeQuote>(url, payload, { headers: authHeaders() })).data;
}

export async function cancelTakes(projectId: string, batchId: string) {
  const url = `/api/v1/web/projects/${encodeURIComponent(projectId)}/take-batches/${batchId}/cancel`;
  await client.post(url, {}, { headers: authHeaders() });
}

export function choiceKey() {
  return Array.from(crypto.getRandomValues(new Uint32Array(4))).join("-");
}

export async function presentCandidates(projectId: string, index: number, stage: "video" | "frame", order: number[]) {
  const url = `/api/v1/web/projects/${encodeURIComponent(projectId)}/clips/${index}/presentations`;
  const presentation_id = choiceKey();
  await client.post(url, { stage, order, presentation_id }, { headers: authHeaders() });
  return presentation_id;
}

export async function selectClipVersion(
  projectId: string,
  index: number,
  version: number,
  presentation_id?: string,
): Promise<WebProjectDetail> {
  const resp = await client.post<WebProjectDetail>(
    `/api/v1/web/projects/${encodeURIComponent(projectId)}/clips/${index}/versions/${version}/select`,
    { presentation_id, request_id: choiceKey() },
    { headers: authHeaders() },
  );
  return resp.data;
}

// ── Round 2 ──

export async function fetchProjectEstimate(projectId: string): Promise<CostEstimateResponse> {
  const resp = await client.get<CostEstimateResponse>(
    `/api/v1/web/projects/${encodeURIComponent(projectId)}/estimate`,
    { headers: authHeaders() },
  );
  return resp.data;
}

export async function fetchCharacterLibrary(): Promise<CharacterLibraryResponse> {
  const resp = await client.get<CharacterLibraryResponse>("/api/v1/web/characters", {
    headers: authHeaders(),
  });
  return resp.data;
}

function readAsDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(reader.error || new Error(tx("读取文件失败")));
    reader.readAsDataURL(file);
  });
}

const characterUrl = (key: string) => `/api/v1/web/characters/${encodeURIComponent(key)}`;

export async function createCharacter(input: CharacterInput): Promise<CharacterLibraryItem> {
  const resp = await client.post<CharacterLibraryItem>("/api/v1/web/characters", input, {
    headers: authHeaders(),
  });
  return resp.data;
}

export async function updateCharacter(
  key: string,
  patch: Partial<CharacterInput>,
): Promise<CharacterLibraryItem> {
  const resp = await client.patch<CharacterLibraryItem>(characterUrl(key), patch, { headers: authHeaders() });
  return resp.data;
}

export async function copyCharacter(key: string): Promise<CharacterLibraryItem> {
  const resp = await client.post<CharacterLibraryItem>(`${characterUrl(key)}/copy`, null, {
    headers: authHeaders(),
  });
  return resp.data;
}

export async function deleteCharacter(key: string): Promise<void> {
  await client.delete(characterUrl(key), { headers: authHeaders() });
}

export async function uploadCharacterConsent(
  key: string,
  consent: { signer: string; scope: string; confirmed: boolean },
  file: File,
): Promise<CharacterLibraryItem> {
  const resp = await client.post<CharacterLibraryItem>(
    `${characterUrl(key)}/consent`,
    { ...consent, filename: file.name, data_base64: await readAsDataUrl(file) },
    { headers: authHeaders(), timeout: 60_000 },
  );
  return resp.data;
}

export async function uploadCharacterAsset(
  key: string,
  view: string,
  file: File,
): Promise<CharacterAssetItem> {
  const dataUrl = await readAsDataUrl(file);
  const resp = await client.post<CharacterAssetItem>(
    `/api/v1/web/characters/${encodeURIComponent(key)}/assets`,
    { view, filename: file.name, data_base64: dataUrl },
    { headers: authHeaders(), timeout: 60_000 },
  );
  return resp.data;
}

export async function patchCharacterAsset(
  assetId: string,
  patch: { enabled?: boolean; view?: string },
): Promise<CharacterAssetItem> {
  const resp = await client.patch<CharacterAssetItem>(
    `/api/v1/web/character-assets/${encodeURIComponent(assetId)}`,
    patch,
    { headers: authHeaders() },
  );
  return resp.data;
}

export async function requestTurnaround(
  key: string,
  views: string[],
  confirm: boolean,
): Promise<TurnaroundResponse> {
  const resp = await client.post<TurnaroundResponse>(
    `/api/v1/web/characters/${encodeURIComponent(key)}/turnaround`,
    { views, confirm },
    { headers: authHeaders(), timeout: 300_000 },
  );
  return resp.data;
}

export async function adoptTurnaroundCandidate(
  key: string,
  candidate: string,
  view: string,
): Promise<CharacterAssetItem> {
  const resp = await client.post<CharacterAssetItem>(
    `/api/v1/web/characters/${encodeURIComponent(key)}/candidates/adopt`,
    { candidate, view },
    { headers: authHeaders() },
  );
  return resp.data;
}

/** 已通过的镜头单独重拍（不回退审核进度）；新版本出来后要自己挑一个换上 */
export async function reshootProjectClip(
  projectId: string,
  index: number,
  payload: ReshootClipPayload,
): Promise<{ project_id: string; index: number; status: string }> {
  const resp = await client.post<{ project_id: string; index: number; status: string }>(
    `/api/v1/web/projects/${encodeURIComponent(projectId)}/clips/${index}/reshoot`,
    payload,
  );
  return resp.data;
}

/** 给一个镜头先出 1–4 张首帧，挑好再拍视频 */
export async function makeFrameOptions(
  projectId: string,
  index: number,
  payload: { n: number; note?: string; estimated_cost_cny?: number; blind?: boolean; extra_max_cny?: number },
): Promise<{ project_id: string; index: number; status: string; estimated_cost_cny: number }> {
  const resp = await client.post<{ project_id: string; index: number; status: string; estimated_cost_cny: number }>(
    `/api/v1/web/projects/${encodeURIComponent(projectId)}/clips/${index}/frames`,
    { ...payload, request_id: choiceKey() },
  );
  return resp.data;
}

/** 从某一版视频里截一帧，放进镜头 index 的首帧里，不花钱 */
export async function grabFrame(
  projectId: string, index: number, payload: { shot: number; version: number; time_sec: number },
): Promise<{ n: number; project: WebProjectDetail }> {
  return (await client.post<{ n: number; project: WebProjectDetail }>(
    `/api/v1/web/projects/${encodeURIComponent(projectId)}/clips/${index}/frames/grab`, payload)).data;
}

/** 按一句话改一张首帧，另出一张（计费一张图） */
export async function editFrame(projectId: string, index: number, n: number, note: string, cost: number): Promise<{ status: string }> {
  return (await client.post<{ status: string }>(
    `/api/v1/web/projects/${encodeURIComponent(projectId)}/clips/${index}/frames/${n}/edit`, { note, estimated_cost_cny: cost })).data;
}

/** 用几张图合成一张首帧（计费一张图） */
export async function composeFrame(projectId: string, index: number, refs: PictureRef[], note: string, cost: number): Promise<{ status: string }> {
  return (await client.post<{ status: string }>(
    `/api/v1/web/projects/${encodeURIComponent(projectId)}/clips/${index}/frames/compose`, { refs, note, estimated_cost_cny: cost })).data;
}

/** 把一张首帧存成场景或道具，放上画布；不花钱 */
export async function keepFrameAsMaterial(
  projectId: string, index: number, n: number, kind: MaterialKind, title: string,
): Promise<{ on_canvas: boolean; project: WebProjectDetail }> {
  return (await client.post<{ on_canvas: boolean; project: WebProjectDetail }>(
    `/api/v1/web/projects/${encodeURIComponent(projectId)}/clips/${index}/frames/${n}/material`, { kind, title })).data;
}

/** 用第 n 张首帧拍这一镜（0 = 回到自动），不花钱 */
export async function pickFrameOption(projectId: string, index: number, n: number, candidateId?: string | null, presentation_id?: string): Promise<void> {
  await client.post(`/api/v1/web/projects/${encodeURIComponent(projectId)}/clips/${index}/frames/pick`, { n, candidate_id: candidateId, presentation_id, request_id: choiceKey() });
}

/** 成片之后换了镜头版本：按各镜头当前版本重新合成成片 */
export async function recomposeProject(projectId: string): Promise<{ project_id: string; status: string }> {
  const resp = await client.post<{ project_id: string; status: string }>(
    `/api/v1/web/projects/${encodeURIComponent(projectId)}/recompose`,
  );
  return resp.data;
}

export async function setDraftMode(id: string, enabled: boolean): Promise<WebProjectDetail> {
  const url = `/api/v1/web/projects/${encodeURIComponent(id)}/draft-mode`;
  return (await client.put<WebProjectDetail>(url, { enabled }, { headers: authHeaders() })).data;
}

/** shots 不传 = 全部可出的镜头 */
export async function fetchFinalPlan(id: string, shots?: number[]): Promise<FinalPlan> {
  const url = `/api/v1/web/projects/${encodeURIComponent(id)}/final-plan`;
  return (await client.get<FinalPlan>(url, { headers: authHeaders(), params: shots ? { shots: shots.join(",") } : {} })).data;
}

export async function makeFinals(id: string, planId: string, shots: number[]): Promise<void> {
  const url = `/api/v1/web/projects/${encodeURIComponent(id)}/finals`;
  await client.post(url, { plan_id: planId, shots }, { headers: authHeaders() });
}

/** 重拍镜头里的几秒：先报价，不花钱。不传位置时给一个默认的（最短、一直到结尾） */
export async function fetchPartPlan(
  id: string, index: number, params: { version?: number; start?: number; length?: number },
): Promise<PartPlan> {
  const url = `/api/v1/web/projects/${encodeURIComponent(id)}/clips/${index}/part-plan`;
  return (await client.get<PartPlan>(url, { headers: authHeaders(), params })).data;
}

export async function reshootPart(
  id: string, index: number, payload: Pick<PartPlan, "plan_id" | "version" | "start_sec" | "length_sec"> & { note: string },
): Promise<void> {
  const url = `/api/v1/web/projects/${encodeURIComponent(id)}/clips/${index}/reshoot-part`;
  await client.post(url, payload, { headers: authHeaders() });
}

export async function fetchRefreshPlan(id: string): Promise<RefreshPlan> {
  const url = `/api/v1/web/projects/${encodeURIComponent(id)}/refresh-plan`;
  return (await client.get<RefreshPlan>(url)).data;
}

export async function refreshProject(id: string, planId: string): Promise<void> {
  await client.post(`/api/v1/web/projects/${encodeURIComponent(id)}/refresh`, { plan_id: planId });
}
