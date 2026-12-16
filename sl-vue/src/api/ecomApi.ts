import client from "./client";
import { authHeaders } from "./webApi";
import type {
  CreateEcomJobPayload,
  EcomImagePayload,
  EcomJobDetail,
  EcomJobSummary,
  EcomOptions,
} from "@/types/ecom";

const BASE = "/api/v1/web/ecom";

export function fileToDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(reader.error || new Error("读取图片失败"));
    reader.readAsDataURL(file);
  });
}

export async function filesToPayload(files: File[]): Promise<EcomImagePayload[]> {
  return Promise.all(files.map(async (f) => ({ filename: f.name, data_base64: await fileToDataUrl(f) })));
}

export async function fetchEcomOptions(): Promise<EcomOptions> {
  return (await client.get<EcomOptions>(`${BASE}/options`, { headers: authHeaders() })).data;
}

export async function listEcomJobs(): Promise<EcomJobSummary[]> {
  return (await client.get<{ jobs: EcomJobSummary[] }>(`${BASE}/jobs`, { headers: authHeaders() })).data.jobs;
}

export async function fetchEcomJob(jobId: string): Promise<EcomJobDetail> {
  return (
    await client.get<EcomJobDetail>(`${BASE}/jobs/${encodeURIComponent(jobId)}`, { headers: authHeaders() })
  ).data;
}

export async function createEcomJob(payload: CreateEcomJobPayload): Promise<EcomJobDetail> {
  return (
    await client.post<EcomJobDetail>(`${BASE}/jobs`, payload, { headers: authHeaders(), timeout: 120_000 })
  ).data;
}

export async function resumeEcomJob(jobId: string): Promise<EcomJobDetail> {
  return (
    await client.post<EcomJobDetail>(`${BASE}/jobs/${encodeURIComponent(jobId)}/resume`, null, {
      headers: authHeaders(),
    })
  ).data;
}
