import client from "./client";
import { authHeaders } from "./webApi";
import type { EcomImagePayload } from "@/types/ecom";

export interface EffectTemplate {
  id: string;
  category: string;
  title: string;
  hint: string;
  /** 转场：要开头和结尾两张图 */
  two_images: boolean;
}

export interface EffectProvider {
  name: string;
  label: string;
  available: boolean;
  price_verified: boolean;
  native_audio: string;
  two_images: boolean;
  /** 秒数 -> 元 */
  prices: Record<string, number>;
}

export interface EffectCatalog {
  categories: { id: string; title: string }[];
  templates: EffectTemplate[];
  providers: EffectProvider[];
  default_provider: string;
  fake_mode: boolean;
}

export type EffectAspect = "9:16" | "1:1" | "16:9";

export interface EffectJob {
  id: string;
  template_id: string;
  title: string;
  note: string;
  provider: string;
  duration_sec: number;
  aspect_ratio: EffectAspect;
  price_cny: number;
  cost_cny: number;
  status: "queued" | "running" | "done" | "failed" | "pending" | "interrupted";
  status_label: string;
  error: string;
  warnings: string[];
  two_images: boolean;
  resumable: boolean;
  /** 再试一次要付的钱；等待模型结果时是 0 */
  retry_cny: number;
  maybe_charged: boolean;
  image_urls: string[];
  video_url: string;
  download_url: string;
  created_at: string;
}

export interface CreateEffectPayload {
  template_id: string;
  provider: string;
  duration_sec: number;
  aspect_ratio: EffectAspect;
  note: string;
  images: EcomImagePayload[];
  agreed_cny: number;
}

const BASE = "/api/v1/web/effects";
const opts = (timeout?: number) => ({ headers: authHeaders(), ...(timeout ? { timeout } : {}) });

export async function fetchEffectCatalog(): Promise<EffectCatalog> {
  return (await client.get<EffectCatalog>(`${BASE}/templates`, opts())).data;
}
export async function listEffectJobs(): Promise<EffectJob[]> {
  return (await client.get<{ jobs: EffectJob[] }>(`${BASE}/jobs`, opts())).data.jobs;
}
export async function createEffect(payload: CreateEffectPayload): Promise<EffectJob> {
  return (await client.post<EffectJob>(`${BASE}/jobs`, payload, opts(120_000))).data;
}
export async function retryEffect(id: string, agreed_cny: number): Promise<EffectJob> {
  return (await client.post<EffectJob>(`${BASE}/jobs/${encodeURIComponent(id)}/retry`, { agreed_cny }, opts())).data;
}
export async function deleteEffect(id: string): Promise<void> {
  await client.delete(`${BASE}/jobs/${encodeURIComponent(id)}`, opts());
}
