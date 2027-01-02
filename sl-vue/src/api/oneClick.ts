import client from "./client";
import type { Brief, Draft, StoryProject } from "@/components/oneclick/story";

const projects = "/api/v1/web/one-click";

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
