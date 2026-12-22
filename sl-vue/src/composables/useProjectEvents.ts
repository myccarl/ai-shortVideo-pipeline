import { getCurrentInstance, onUnmounted, ref, type Ref } from "vue";
import { buildEventsStreamUrl } from "@/api/webApi";
import type { WebProjectEvent } from "@/types/web";

export type SseConnectionState = "idle" | "connecting" | "open" | "reconnecting" | "closed";

export interface EventSourceLike {
  onopen: ((ev: Event) => unknown) | null;
  onmessage: ((ev: MessageEvent) => unknown) | null;
  onerror: ((ev: Event) => unknown) | null;
  addEventListener(type: string, listener: (ev: MessageEvent) => void): void;
  close(): void;
}

export interface UseProjectEventsOptions {
  projectId: string;
  initialLastEventId?: number;
  onEvent: (event: WebProjectEvent) => void;
  createEventSource?: (url: string) => EventSourceLike;
  baseReconnectMs?: number;
  maxReconnectMs?: number;
}

const NAMED_EVENTS = ["message", "file", "progress", "status", "scene_order"] as const;

export function useProjectEvents(options: UseProjectEventsOptions): {
  connectionState: Ref<SseConnectionState>;
  lastEventId: Ref<number>;
  reconnectAttempts: Ref<number>;
  connect: (afterId?: number) => void;
  disconnect: () => void;
} {
  const connectionState = ref<SseConnectionState>("idle");
  const lastEventId = ref<number>(options.initialLastEventId ?? 0);
  const reconnectAttempts = ref<number>(0);

  let source: EventSourceLike | null = null;
  let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  let manuallyClosed = false;

  const baseReconnectMs = options.baseReconnectMs ?? 1000;
  const maxReconnectMs = options.maxReconnectMs ?? 10_000;
  const factory =
    options.createEventSource ?? ((url: string) => new EventSource(url) as unknown as EventSourceLike);

  function clearTimer(): void {
    if (reconnectTimer !== null) {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
  }

  function closeSource(): void {
    if (source) {
      source.close();
      source = null;
    }
  }

  function handleMessage(raw: MessageEvent): void {
    if (!raw.data || typeof raw.data !== "string") return;
    try {
      const parsed = JSON.parse(raw.data) as WebProjectEvent;
      const evId = Number(parsed.id || raw.lastEventId || 0);
      if (evId > 0) {
        if (evId <= lastEventId.value) return;
        lastEventId.value = evId;
      }
      options.onEvent(parsed);
    } catch {
      // Ignore malformed/comment chunks
    }
  }

  function scheduleReconnect(): void {
    if (manuallyClosed) return;
    clearTimer();
    const delay = Math.min(maxReconnectMs, baseReconnectMs * Math.pow(2, reconnectAttempts.value));
    reconnectAttempts.value += 1;
    connectionState.value = "reconnecting";
    reconnectTimer = setTimeout(() => {
      if (!manuallyClosed) {
        openStream();
      }
    }, delay);
  }

  function openStream(): void {
    closeSource();
    clearTimer();
    connectionState.value = reconnectAttempts.value > 0 ? "reconnecting" : "connecting";

    const url = buildEventsStreamUrl(options.projectId, lastEventId.value);
    const es = factory(url);
    source = es;

    es.onopen = () => {
      reconnectAttempts.value = 0;
      connectionState.value = "open";
    };

    es.onmessage = handleMessage;
    for (const evType of NAMED_EVENTS) {
      es.addEventListener(evType, handleMessage);
    }

    es.onerror = () => {
      closeSource();
      scheduleReconnect();
    };
  }

  function connect(afterId?: number): void {
    manuallyClosed = false;
    if (typeof afterId === "number" && afterId > lastEventId.value) {
      lastEventId.value = afterId;
    }
    reconnectAttempts.value = 0;
    openStream();
  }

  function disconnect(): void {
    manuallyClosed = true;
    clearTimer();
    closeSource();
    connectionState.value = "closed";
  }

  if (getCurrentInstance()) {
    onUnmounted(() => {
      disconnect();
    });
  }

  return {
    connectionState,
    lastEventId,
    reconnectAttempts,
    connect,
    disconnect,
  };
}
