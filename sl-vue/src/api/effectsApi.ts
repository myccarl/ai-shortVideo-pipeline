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

export type StoryVoice = "en" | "ru" | "zh";
export type StoryMode = "both" | StoryVoice | "ru_zh" | "zh_ru" | "en_ru" | "ru_en" | "zh_en" | "off";
export interface StoryLanguages { voice: StoryVoice; mode: StoryMode }
export interface StoryLine { en: string; ru: string; zh: string; start: number; end: number; advance: number }
export interface StoryCard {
  id: string; revision: number; status: string; running: boolean; cover: string; source: string;
  spent: number; error: string; updated_at: string; example?: string; short?: string; stills?: string[];
}
export interface StoryCatalog {
  jobs: StoryCard[]; scenes: [string, number, number, string][]; indices: number[]; defaults: StoryLine[];
}
export interface Story extends StoryCard, StoryLanguages {
  review?: string; approved: boolean; lines: StoryLine[]; refs: string[]; trial: string[];
  held: number; resume: boolean; uncertain: boolean; warnings: string[]; trial_warnings: string[];
  parts: Record<string,string>;
  versions: { kind: "trial" | "full"; video: string; srt: string; created: string; mode: StoryMode; voice: StoryVoice; warnings: string[] }[];
  plans: Record<string,{total: number; available: boolean; rows: {unit: string; label: string; cny: number}[]}>;
}
const stories = BASE + "/stories";
export async function storyCatalog(): Promise<StoryCatalog> {
  return (await client.get(stories)).data;
}
export async function getStory(id: string): Promise<Story> {
  return (await client.get(stories + "/" + encodeURIComponent(id))).data;
}
export async function newStory(image: EcomImagePayload, languages: StoryLanguages): Promise<Story> {
  return (await client.post(stories, { image, ...languages }, opts(120000))).data;
}
export async function editStory(s: Story): Promise<Story> {
  const { revision, approved, lines, mode, voice } = s;
  return (await client.put(stories + "/" + s.id, { revision, approved, lines, mode, voice })).data;
}
export async function runStory(s: Story, action: string, consent: boolean): Promise<Story> {
  const plan = s.plans[action];
  return (await client.post(stories + "/" + s.id + "/actions", {
    revision: s.revision, action, units: plan?.rows.map(r => r.unit) ?? [], agreed_cny: plan?.total ?? 0, consent,
  })).data;
}
export async function deleteStory(s: Story): Promise<void> {
  await client.delete(stories + "/" + s.id, { params: { revision: s.revision } });
}
