import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useProjectEvents, type EventSourceLike } from "@/composables/useProjectEvents";
import type { WebProjectEvent } from "@/types/web";

class FakeEventSource implements EventSourceLike {
  url: string;
  closed = false;
  onopen: ((ev: Event) => unknown) | null = null;
  onmessage: ((ev: MessageEvent) => unknown) | null = null;
  onerror: ((ev: Event) => unknown) | null = null;
  private listeners = new Map<string, Array<(ev: MessageEvent) => void>>();

  constructor(url: string) {
    this.url = url;
  }

  addEventListener(type: string, listener: (ev: MessageEvent) => void): void {
    const arr = this.listeners.get(type) ?? [];
    arr.push(listener);
    this.listeners.set(type, arr);
  }

  close(): void {
    this.closed = true;
  }

  emitOpen(): void {
    this.onopen?.(new Event("open"));
  }

  emitNamed(type: string, data: WebProjectEvent): void {
    const ev = new MessageEvent(type, {
      data: JSON.stringify(data),
      lastEventId: String(data.id),
    });
    for (const fn of this.listeners.get(type) ?? []) {
      fn(ev);
    }
  }

  emitError(): void {
    this.onerror?.(new Event("error"));
  }
}

describe("useProjectEvents", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("connects with initial after cursor, deduplicates events, and updates lastEventId", () => {
    const created: FakeEventSource[] = [];
    const received: WebProjectEvent[] = [];

    const sse = useProjectEvents({
      projectId: "P100",
      initialLastEventId: 5,
      onEvent: (ev) => received.push(ev),
      createEventSource: (url) => {
        const es = new FakeEventSource(url);
        created.push(es);
        return es;
      },
    });

    sse.connect();
    expect(created).toHaveLength(1);
    expect(created[0].url).toContain("/api/v1/web/projects/P100/events?after=5");
    expect(sse.connectionState.value).toBe("connecting");

    created[0].emitOpen();
    expect(sse.connectionState.value).toBe("open");

    // Duplicate/older event (id <= 5) is ignored
    created[0].emitNamed("message", {
      id: 5,
      project_id: "P100",
      type: "message",
      payload: { text: "old" },
      created_at: "",
    });
    expect(received).toHaveLength(0);

    // Newer events are emitted and advance cursor
    created[0].emitNamed("progress", {
      id: 6,
      project_id: "P100",
      type: "progress",
      payload: { progress: 40, message: "生成第 1 段" },
      created_at: "",
    });
    created[0].emitNamed("file", {
      id: 7,
      project_id: "P100",
      type: "file",
      payload: { asset_id: "A1", kind: "video" },
      created_at: "",
    });

    expect(received.map((e) => e.id)).toEqual([6, 7]);
    expect(sse.lastEventId.value).toBe(7);

    sse.disconnect();
    expect(created[0].closed).toBe(true);
    expect(sse.connectionState.value).toBe("closed");
  });

  it("reconnects with backoff and updated ?after= cursor after error", () => {
    const created: FakeEventSource[] = [];
    const received: WebProjectEvent[] = [];

    const sse = useProjectEvents({
      projectId: "P200",
      initialLastEventId: 0,
      baseReconnectMs: 500,
      maxReconnectMs: 2000,
      onEvent: (ev) => received.push(ev),
      createEventSource: (url) => {
        const es = new FakeEventSource(url);
        created.push(es);
        return es;
      },
    });

    sse.connect();
    created[0].emitOpen();
    created[0].emitNamed("message", {
      id: 12,
      project_id: "P200",
      type: "message",
      payload: { text: "ok" },
      created_at: "",
    });

    // Simulate drop
    created[0].emitError();
    expect(created[0].closed).toBe(true);
    expect(sse.connectionState.value).toBe("reconnecting");
    expect(sse.reconnectAttempts.value).toBe(1);

    // Advance timer -> reconnects with after=12
    vi.advanceTimersByTime(500);
    expect(created).toHaveLength(2);
    expect(created[1].url).toContain("after=12");

    // Second error -> exponential backoff (1000ms)
    created[1].emitError();
    vi.advanceTimersByTime(999);
    expect(created).toHaveLength(2);
    vi.advanceTimersByTime(1);
    expect(created).toHaveLength(3);

    // Manual disconnect stops further reconnects
    sse.disconnect();
    created[2].emitError();
    vi.advanceTimersByTime(5000);
    expect(created).toHaveLength(3);
  });
});
