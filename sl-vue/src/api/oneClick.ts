import client from "./client";
import type { Brief, Draft, StoryProject } from "@/components/oneclick/story";

const projects = "/api/v1/web/one-click";

export interface WriterOptions {
  enabled: boolean;
  model: string;
  reserve_cny: number;
}
export type WritingRequest =
  | { topic: string; locale: Brief["locale"]; ratio: Draft["ratio"]; seconds: number }
  | { project_id: string; base: number; source: number };

export async function getWriter() {
  return (await client.get<WriterOptions>(`${projects}/writer`)).data;
}

export async function writeStory(request: WritingRequest, confirmed: number) {
  return (await client.post<StoryProject>(`${projects}/write`, {
    ...request, confirmed_cny: confirmed, request_id: crypto.randomUUID(),
  }, { timeout: 180_000 })).data;
}

export async function createStory(brief: Brief, draft: Draft) {
  return (await client.post<StoryProject>(projects, { ...brief, draft })).data;
}

export async function getStory(id: string) {
  return (await client.get<StoryProject>(`${projects}/${encodeURIComponent(id)}`)).data;
}

export async function saveVersion(project: StoryProject, draft: Draft) {
  return (await client.post<StoryProject>(`${projects}/${encodeURIComponent(project.id)}/versions`, {
    base: project.versions.length, draft,
  })).data;
}
