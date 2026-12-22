export interface PendingExperimentConfirm {
  request_id: string;
  preview_hash: string;
  scope_prefix: string;
  payload: Record<string, unknown>;
  state: "submitting" | "unresolved";
}

export function buildExperimentScopePrefix(workspaceId: string, actorId: string, projectId: string): string {
  return JSON.stringify([workspaceId || "default", actorId || "local", projectId]);
}

export function buildExperimentConfirmKey(scopePrefix: string, previewHash: string): string {
  return `${scopePrefix}::${previewHash}`;
}
