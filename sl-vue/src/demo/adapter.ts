import { addFilms } from "./films";
import axios, { AxiosError, type AxiosAdapter, type AxiosResponse, type InternalAxiosRequestConfig } from "axios";
import { DEMO_READ_ONLY_MESSAGE, setDemoMedia } from "./mode";

type Snapshot = Record<string, unknown>;

let snapshot: Promise<Snapshot> | null = null;

function loadSnapshot(): Promise<Snapshot> {
  snapshot ??= fetch(`${import.meta.env.BASE_URL}demo-data/snapshot.json`).then((r) => {
    if (!r.ok) throw new Error(`演示数据加载失败（${r.status}）`);
    return r.json() as Promise<Snapshot>;
  }).then((data) => {
    addFilms(data);
    setDemoMedia((data.media ?? {}) as Record<string, string>);
    return data;
  });
  return snapshot;
}

/** "GET /api/v1/web/projects" for any absolute or relative request URL; the query is ignored. */
export function requestKey(config: InternalAxiosRequestConfig): string {
  const raw = `${config.baseURL || ""}${config.url || ""}`.replace(/^https?:\/\/[^/]+/, "");
  const path = raw.split("?")[0].replace(/\/+$/, "") || "/";
  return `${(config.method || "get").toUpperCase()} ${path}`;
}

function respond(config: InternalAxiosRequestConfig, status: number, data: unknown): AxiosResponse {
  return { data, status, statusText: String(status), headers: {}, config };
}

function fail(config: InternalAxiosRequestConfig, status: number, detail: string): never {
  const response = respond(config, status, { detail });
  throw new AxiosError(detail, AxiosError.ERR_BAD_REQUEST, config, null, response);
}

export const demoAdapter: AxiosAdapter = async (config) => {
  const data = await loadSnapshot();
  const key = requestKey(config);
  const [method, path] = key.split(" ");
  if (method === "GET" || method === "HEAD") {
    if (key in data) return respond(config, 200, data[key]);
    fail(config, 404, "演示数据里没有这一项");
  }
  // signing in and out always works, as the demo administrator
  if (path.endsWith("/auth/login")) return respond(config, 200, { token: "demo", me: data["GET /api/v1/web/auth/me"] });
  if (path.endsWith("/auth/logout")) return respond(config, 200, { ok: true });
  // the canvas notes which takes it showed; there is nothing to keep here, and no reason to complain
  if (path.endsWith("/presentations")) return respond(config, 200, {});
  fail(config, 403, DEMO_READ_ONLY_MESSAGE);
};

/** Answer every request from the snapshot, and keep live event streams quiet. */
export function installDemo(...instances: { defaults: { adapter?: unknown } }[]): void {
  axios.defaults.adapter = demoAdapter;
  for (const inst of instances) inst.defaults.adapter = demoAdapter;
  class SilentEventSource {
    onmessage = null;
    onerror = null;
    onopen: (() => void) | null = null;
    readyState = 1;
    constructor() {
      setTimeout(() => this.onopen?.());
    }
    addEventListener(): void {}
    removeEventListener(): void {}
    close(): void {}
  }
  (window as unknown as { EventSource: unknown }).EventSource = SilentEventSource;
}
