export interface PendingExperimentConfirm {
  request_id: string;
  preview_hash: string;
  scope_prefix: string;
  payload: Record<string, unknown>;
  state: "submitting" | "unresolved";
}

export interface ExperimentConfirmResolution {
  scope_prefix: string;
  preview_hash: string;
  request_id: string;
  source: "post" | "list";
  outcome: "succeeded" | "rejected" | "unresolved";
  experiment?: Record<string, unknown>;
  error?: unknown;
}

export type ExperimentConfirmListener = (event: ExperimentConfirmResolution) => void;

interface SettledRecord {
  outcome: "succeeded" | "rejected";
  experiment?: Record<string, unknown>;
}

interface ConfirmHub {
  listeners: Set<ExperimentConfirmListener>;
  settledByRequest: Map<string, SettledRecord>;
  notifiedCreatedIds: Set<string>;
}

const hubs = new WeakMap<Map<string, PendingExperimentConfirm>, ConfirmHub>();

function getHub(map: Map<string, PendingExperimentConfirm>): ConfirmHub {
  let hub = hubs.get(map);
  if (!hub) {
    hub = {
      listeners: new Set(),
      settledByRequest: new Map(),
      notifiedCreatedIds: new Set(),
    };
    hubs.set(map, hub);
  }
  return hub;
}

function requestKey(scopePrefix: string, requestId: string): string {
  return `${scopePrefix}::req::${requestId}`;
}

function createdKey(scopePrefix: string, experimentId: string): string {
  return `${scopePrefix}::exp::${experimentId}`;
}

export function buildExperimentScopePrefix(workspaceId: string, actorId: string, projectId: string): string {
  return JSON.stringify([workspaceId || "default", actorId || "local", projectId]);
}

export function buildExperimentConfirmKey(scopePrefix: string, previewHash: string): string {
  return `${scopePrefix}::${previewHash}`;
}

export function subscribeConfirmEvents(
  map: Map<string, PendingExperimentConfirm>,
  listener: ExperimentConfirmListener,
): () => void {
  const hub = getHub(map);
  hub.listeners.add(listener);
  return () => {
    hub.listeners.delete(listener);
  };
}

export function emitConfirmEvent(
  map: Map<string, PendingExperimentConfirm>,
  event: ExperimentConfirmResolution,
  excludeListener?: ExperimentConfirmListener,
): void {
  const hub = getHub(map);
  for (const listener of [...hub.listeners]) {
    if (listener === excludeListener) continue;
    listener(event);
  }
}

export function getSucceededExperiments(
  map: Map<string, PendingExperimentConfirm>,
  scopePrefix: string,
): Record<string, unknown>[] {
  const hub = getHub(map);
  const marker = `${scopePrefix}::req::`;
  const out: Record<string, unknown>[] = [];
  for (const [key, rec] of hub.settledByRequest.entries()) {
    if (key.startsWith(marker) && rec.outcome === "succeeded" && rec.experiment) {
      out.push(rec.experiment);
    }
  }
  return out;
}

export function isRequestSettled(
  map: Map<string, PendingExperimentConfirm>,
  scopePrefix: string,
  requestId: string,
): boolean {
  return getHub(map).settledByRequest.has(requestKey(scopePrefix, requestId));
}

export function getSettledRecord(
  map: Map<string, PendingExperimentConfirm>,
  scopePrefix: string,
  requestId: string,
): SettledRecord | undefined {
  return getHub(map).settledByRequest.get(requestKey(scopePrefix, requestId));
}

export function markRequestSettled(
  map: Map<string, PendingExperimentConfirm>,
  scopePrefix: string,
  requestId: string,
  outcome: "succeeded" | "rejected",
  experiment?: Record<string, unknown>,
): boolean {
  const hub = getHub(map);
  const key = requestKey(scopePrefix, requestId);
  if (hub.settledByRequest.has(key)) return false;
  hub.settledByRequest.set(key, { outcome, experiment });
  return true;
}

export function markCreatedNotified(
  map: Map<string, PendingExperimentConfirm>,
  scopePrefix: string,
  experimentId: string,
): boolean {
  if (!experimentId) return false;
  const hub = getHub(map);
  const key = createdKey(scopePrefix, experimentId);
  if (hub.notifiedCreatedIds.has(key)) return false;
  hub.notifiedCreatedIds.add(key);
  return true;
}

/** Delete pending entry ONLY if it still belongs to the exact same request_id. */
export function deletePendingIfMatches(
  map: Map<string, PendingExperimentConfirm>,
  confirmKey: string,
  requestId: string,
): boolean {
  const current = map.get(confirmKey);
  if (!current || current.request_id !== requestId) return false;
  map.delete(confirmKey);
  return true;
}
