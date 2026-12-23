import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import ExperimentBatch from "@/components/canvas2/ExperimentBatch.vue";

const { get, post } = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
}));

vi.mock("@/api/client", () => ({
  default: { get, post },
}));

function sampleQuote(overrides: Record<string, unknown> = {}) {
  return {
    quote_id: "q".repeat(64),
    input_hash: "i".repeat(64),
    rule_version: "exp-batch-v1",
    rate_version: "offline-cents-v1",
    is_simulated: true,
    transition: "cut",
    control: {
      label: "R",
      branch_id: "BR",
      branch_revision: 1,
      final_asset_id: "RF",
      final_sha256: "a".repeat(64),
      new_cost_cny: 0,
      history_paid_cny: 0.27,
      known_history_subtotal_cny: 0.27,
    },
    variants: {
      A: { label: "A", branch_id: "BA", branch_revision: 1, factor: "hook", title: "钩子", new_image_count: 0, new_video_count: 0, new_voice_count: 1, gross_limit_cny: 0.26, owned_limit_cny: 0.26, reused_items: [{}], shared_refs: [], total_seconds: 12 },
      B: { label: "B", branch_id: "BB", branch_revision: 1, factor: "opening_shot", title: "俯拍", new_image_count: 0, new_video_count: 1, new_voice_count: 0, gross_limit_cny: 2.95, owned_limit_cny: 2.95, reused_items: [{}], shared_refs: [], total_seconds: 12 },
      C: { label: "C", branch_id: "BC", branch_revision: 1, factor: "bgm", title: "音乐", new_image_count: 0, new_video_count: 0, new_voice_count: 0, gross_limit_cny: 0.25, owned_limit_cny: 0.25, reused_items: [{}], shared_refs: [], bgm: { filename: "chill_warm_pad.mp3" }, total_seconds: 12 },
    },
    actions: [],
    shared_savings_cny: 0,
    history_paid_cny: 0.27,
    known_history_subtotal_cny: 0.27,
    unknowns: [],
    total_limit_cny: 3.46,
    project_remaining_cny: 99.73,
    workspace_remaining_cny: 499.73,
    can_confirm: true,
    affordable: true,
    blockers: [],
    ...overrides,
  };
}

function sampleBatch(overrides: Record<string, unknown> = {}) {
  return {
    id: "BATCH1",
    experiment_id: "EXP1",
    request_id: "req-1",
    quote_id: "q".repeat(64),
    status: "completed",
    is_simulated: true,
    total_limit_cny: 3.46,
    confirmed_cny: 3.46,
    settled_cny: 3.46,
    unverified_cny: 0,
    released_cny: 0,
    frozen_cny: 0,
    conservation_ok: true,
    outcome: {
      variants: {
        A: { status: "completed", asset_id: "ASSTA", measured_sec: 12.0, branch_revision: 2 },
        B: { status: "completed", asset_id: "ASSTB", measured_sec: 12.0, branch_revision: 2 },
        C: { status: "completed", asset_id: "ASSTC", measured_sec: 12.0, branch_revision: 2, bgm: { filename: "chill_warm_pad.mp3" }, pcm_vs_r: { identical: false, rms_diff: 120.5 } },
      },
    },
    actions: [
      { id: "a1", action_key: "vid:1", seq: 0, kind: "video", owner_label: "B", consumers: ["B"], target_node: "shot:1", order_id: null, task_id: "t1", state: "done", limit_cny: 2.45, settled_cny: 2.45, unverified_cny: 0, released_cny: 0, frozen_cny: 0, receipt: {} },
    ],
    created_at: "2026-12-22T00:00:00Z",
    ...overrides,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  get.mockResolvedValue({ data: { batches: [] } });
});

describe("ExperimentBatch (6b)", () => {
  it("quotes read-only, displays 0/1/0 video counts and simulated label, then confirms with exact quote_id", async () => {
    const w = mount(ExperimentBatch, { props: { projectId: "P", experimentId: "EXP1" } });
    try {
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleQuote() });
      await w.get("[data-testid='batch-quote-btn']").trigger("click");
      await flushPromises();
      expect(w.get("[data-testid='batch-quote-box']").text()).toContain("模拟报价");
      expect(w.get("[data-testid='batch-quote-box']").text()).toContain("¥3.46");

      post.mockResolvedValueOnce({ data: sampleBatch() });
      await w.get("[data-testid='batch-confirm-btn']").trigger("click");
      await flushPromises();
      const confirmPayload = post.mock.calls[1][1];
      expect(confirmPayload.quote_id).toBe("q".repeat(64));
      expect(confirmPayload.maximum_cny).toBe(3.46);
      expect(w.get("[data-testid='batch-active']").text()).toContain("守恒 ✓");
      expect(w.get("[data-testid='batch-out-C']").text()).toContain("chill_warm_pad.mp3");
    } finally {
      w.unmount();
    }
  });

  it("retains the exact request_id on lost acknowledgement / 5xx and disables confirm when unaffordable", async () => {
    const w = mount(ExperimentBatch, { props: { projectId: "P", experimentId: "EXP1" } });
    try {
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleQuote({ affordable: false, blockers: ["工作区月额度不足"] }) });
      await w.get("[data-testid='batch-quote-btn']").trigger("click");
      await flushPromises();
      expect(w.get("[data-testid='batch-confirm-btn']").attributes("disabled")).toBeDefined();

      post.mockResolvedValueOnce({ data: sampleQuote() });
      await w.get("[data-testid='batch-quote-btn']").trigger("click");
      await flushPromises();
      post.mockRejectedValueOnce(new Error("Network Error"));
      await w.get("[data-testid='batch-confirm-btn']").trigger("click");
      await flushPromises();
      const firstId = post.mock.calls[2][1].request_id;
      expect(w.find("[data-testid='batch-unresolved']").exists()).toBe(true);
      expect(w.get("[data-testid='batch-confirm-btn']").text()).toContain("原请求 ID");

      post.mockResolvedValueOnce({ data: sampleBatch({ request_id: firstId }) });
      await w.get("[data-testid='batch-confirm-btn']").trigger("click");
      await flushPromises();
      expect(post.mock.calls[3][1].request_id).toBe(firstId);
    } finally {
      w.unmount();
    }
  });

  it("shows resume button on partial_failed and invokes /resume without re-confirming", async () => {
    get.mockResolvedValueOnce({ data: { batches: [sampleBatch({ status: "partial_failed" })] } });
    const w = mount(ExperimentBatch, { props: { projectId: "P", experimentId: "EXP1" } });
    try {
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleBatch({ status: "completed" }) });
      await w.get("[data-testid='batch-resume-btn']").trigger("click");
      await flushPromises();
      expect(post).toHaveBeenCalledWith(
        "/api/v1/web/projects/P/experiments/EXP1/resume",
        { batch_id: "BATCH1" },
      );
      expect(w.get("[data-testid='batch-active']").text()).toContain("已完成");
    } finally {
      w.unmount();
    }
  });
});

describe("6b request lifecycle (independent review)", () => {
  const props = { projectId: "P", experimentId: "EXP1" };
  const click = async (w: ReturnType<typeof mount>, name: string) => {
    await w.get(`[data-testid="batch-${name}-btn"]`).trigger("click");
    await flushPromises();
  };

  it("does not attach a late EXP1 quote to EXP2", async () => {
    const w = mount(ExperimentBatch, { props });
    try {
      await flushPromises();
      let finish!: (response: unknown) => void;
      post.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
      await click(w, "quote");
      await w.setProps({ experimentId: "EXP2" });
      await flushPromises();
      finish({ data: sampleQuote() });
      await flushPromises();
      expect(w.find("[data-testid='batch-confirm-btn']").exists()).toBe(false);
    } finally { w.unmount(); }
  });

  it("does not display EXP1 output under EXP2 on late confirm", async () => {
    const w = mount(ExperimentBatch, { props });
    try {
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleQuote() });
      await click(w, "quote");
      let finish!: (response: unknown) => void;
      post.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
      await click(w, "confirm");
      await w.setProps({ experimentId: "EXP2" });
      await flushPromises();
      finish({ data: sampleBatch({ id: "STALE-EXP1" }) });
      await flushPromises();
      expect(w.text()).not.toContain("STALE-EXP1");
    } finally { w.unmount(); }
  });

  it("retains the request and body after a lost acknowledgement and EXP1 to EXP2 to EXP1", async () => {
    const w = mount(ExperimentBatch, { props });
    try {
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleQuote() });
      await click(w, "quote");
      post.mockRejectedValueOnce(new Error("Network Error"));
      await click(w, "confirm");
      const original = post.mock.calls[1][1];
      expect(original.request_id).toBeTruthy();
      await w.setProps({ experimentId: "EXP2" });
      await flushPromises();
      await w.setProps({ experimentId: "EXP1" });
      await flushPromises();
      if (!w.find("[data-testid='batch-confirm-btn']").exists()) {
        post.mockResolvedValueOnce({ data: sampleQuote() });
        await click(w, "quote");
      }
      post.mockResolvedValueOnce({ data: sampleBatch({ request_id: original.request_id }) });
      await click(w, "confirm");
      const payloads = post.mock.calls.filter(([url]) => url.endsWith("/confirm")).map(([, body]) => body);
      expect(payloads).toEqual([original, original]);
    } finally { w.unmount(); }
  });

  it("never lets a pre-confirm GET erase the accepted batch", async () => {
    let finish!: (response: unknown) => void;
    get.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
    const w = mount(ExperimentBatch, { props });
    try {
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleQuote() });
      await click(w, "quote");
      post.mockResolvedValueOnce({ data: sampleBatch({ status: "queued" }) });
      await click(w, "confirm");
      expect(w.get("[data-testid='batch-active']").text()).toContain("BATCH1");
      finish({ data: { batches: [] } });
      await flushPromises();
      expect(w.find("[data-testid='batch-active']").exists()).toBe(true);
    } finally { w.unmount(); }
  });
});

describe("Round two batch request ordering", () => {
  it("does not restore a consumed quote after the exact success was reconciled", async () => {
    const w = mount(ExperimentBatch, { props: { projectId: "PX1", experimentId: "EXP1" } });
    const click = async (name: string) => {
      await w.get(`[data-testid="batch-${name}-btn"]`).trigger("click");
      await flushPromises();
    };
    try {
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleQuote() });
      await click("quote");
      post.mockRejectedValueOnce(new Error("ack lost"));
      await click("confirm");
      const rid = post.mock.calls[1][1].request_id;
      let release!: (r: unknown) => void;
      post.mockImplementationOnce(() => new Promise(resolve => { release = resolve; }));
      await click("quote");
      get.mockResolvedValueOnce({ data: { batches: [sampleBatch({ request_id: rid })] } });
      await click("refresh");
      expect(w.find("[data-testid='batch-unresolved']").exists()).toBe(false);
      expect(w.get("[data-testid='batch-active']").text()).toContain("BATCH1");
      release({ data: sampleQuote() });
      await flushPromises();
      const confirm = w.find("[data-testid='batch-confirm-btn']");
      expect(confirm.exists() && confirm.attributes("disabled") === undefined).toBe(false);
    } finally { w.unmount(); }
  });

  it("does not lose the newer pending request to a late success for an older ID in the same scope", async () => {
    const w = mount(ExperimentBatch, { props: { projectId: "PX2", experimentId: "EXP1" } });
    const click = async (name: string) => {
      await w.get(`[data-testid="batch-${name}-btn"]`).trigger("click");
      await flushPromises();
    };
    try {
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleQuote() });
      await click("quote");
      let release!: (r: unknown) => void;
      post.mockImplementationOnce(() => new Promise(resolve => { release = resolve; }));
      await click("confirm");
      const old = post.mock.calls[1][1].request_id;
      await w.setProps({ experimentId: "EXP2" });
      await flushPromises();
      get.mockResolvedValueOnce({ data: { batches: [sampleBatch({ request_id: old })] } });
      await w.setProps({ experimentId: "EXP1" });
      await flushPromises();
      expect(w.get("[data-testid='batch-active']").text()).toContain("BATCH1");
      const q2 = sampleQuote({ quote_id: "2".repeat(64) });
      post.mockResolvedValueOnce({ data: q2 });
      await click("quote");
      post.mockRejectedValueOnce(new Error("second ack lost"));
      await click("confirm");
      const current = post.mock.calls[3][1];
      expect(current.request_id).not.toBe(old);
      release({ data: sampleBatch({ request_id: old }) });
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleBatch({ id: "BATCH2", request_id: current.request_id }) });
      await click("confirm");
      expect(post.mock.calls[4][1]).toEqual(current);
    } finally { w.unmount(); }
  });
});

describe("6b round 3 acknowledgement and action isolation", () => {
  const openBatch = (projectId: string) => mount(ExperimentBatch, { props: { projectId, experimentId: "EXP1" } });
  const click = async (w: ReturnType<typeof openBatch>, name: string) => {
    await w.get(`[data-testid="batch-${name}-btn"]`).trigger("click");
    await flushPromises();
  };

  it("keeps R2 after an unmounted R1 owner responds then the editor reopens", async () => {
    const a = openBatch("R3REL");
    await flushPromises();
    post.mockResolvedValueOnce({ data: sampleQuote() });
    await click(a, "quote");
    let release!: (r: unknown) => void;
    post.mockImplementationOnce(() => new Promise(resolve => { release = resolve; }));
    await click(a, "confirm");
    const r1 = post.mock.calls[1][1].request_id;
    a.unmount();
    const done = sampleBatch({ request_id: r1 });
    get.mockResolvedValue({ data: { batches: [done] } });
    const b = openBatch("R3REL");
    await flushPromises();
    expect(b.find("[data-testid=batch-unresolved]").exists()).toBe(false);
    const quote2 = sampleQuote({ quote_id: "2".repeat(64) });
    post.mockResolvedValueOnce({ data: quote2 });
    await click(b, "quote");
    post.mockRejectedValueOnce(new Error("R2 acknowledgement lost"));
    await click(b, "confirm");
    const payload = post.mock.calls[3][1];
    expect(payload.request_id).not.toBe(r1);
    expect(b.find("[data-testid=batch-unresolved]").exists()).toBe(true);
    release({ data: done });
    await flushPromises();
    b.unmount();
    const c = openBatch("R3REL");
    try {
      await flushPromises();
      const restored = c.find("[data-testid=batch-unresolved]").exists();
      post.mockResolvedValueOnce({ data: quote2 });
      await click(c, "quote");
      post.mockRejectedValueOnce(new Error("retry"));
      await click(c, "confirm");
      console.log("R3 reopened after stale owner", restored, payload.request_id, post.mock.calls[5][1].request_id);
      expect(post.mock.calls[5][1]).toEqual(payload);
      expect(restored).toBe(true);
    } finally { c.unmount(); }
  });

  it("does not leave confirmation or resume permanently busy when both buttons are used", async () => {
    const previous = sampleBatch({ status: "partial_failed" });
    get.mockResolvedValue({ data: { batches: [previous] } });
    const w = openBatch("R3BUSY");
    try {
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleQuote() });
      await click(w, "quote");
      let release!: (r: unknown) => void;
      post.mockImplementationOnce(() => new Promise(resolve => { release = resolve; }));
      await click(w, "confirm");
      post.mockResolvedValueOnce({ data: previous });
      const resume = w.find("[data-testid=batch-resume-btn]");
      if (resume.exists() && resume.attributes("disabled") === undefined) await click(w, "resume");
      release({ data: sampleBatch({ id: "SECOND", request_id: post.mock.calls[1][1].request_id }) });
      await flushPromises();
      console.log("R3 overlap", post.mock.calls.length, w.get("[data-testid=batch-quote-btn]").attributes("disabled"));
      expect(w.get("[data-testid=batch-quote-btn]").attributes("disabled")).toBeUndefined();
      expect(w.get("[data-testid=batch-active]").text()).toContain("SECOND");
    } finally { w.unmount(); }
  });
});

describe("6b request recovery with a full browser session store", () => {
  it("retries the original payload if sessionStorage is readable but writes hit quota", async () => {
    post.mockReset();
    const props = { projectId: "P4", experimentId: "R4FULL" };
    const store = new Map<string, string>();
    vi.stubGlobal("sessionStorage", {
      getItem: (key: string) => store.get(key) ?? null,
      removeItem: (key: string) => store.delete(key),
      setItem: () => { throw new DOMException("storage full", "QuotaExceededError"); },
    });
    const w = mount(ExperimentBatch, { props });
    try {
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleQuote() });
      await w.get("[data-testid=batch-quote-btn]").trigger("click");
      await flushPromises();
      post.mockRejectedValueOnce(new Error("Network Error"));
      await w.get("[data-testid=batch-confirm-btn]").trigger("click");
      await flushPromises();
      const original = post.mock.calls[1][1];
      const warned = w.find("[data-testid=batch-unresolved]").exists();
      post.mockRejectedValueOnce(new Error("Network Error"));
      await w.get("[data-testid=batch-confirm-btn]").trigger("click");
      await flushPromises();
      expect(post.mock.calls[2][1]).toEqual(original);
      expect(warned).toBe(true);
    } finally {
      w.unmount();
      vi.unstubAllGlobals();
    }
  });
});

describe("6b round 5 confirmation across dialog recreation", () => {
  it.each(["quota", "disabled"])("retains the ID after remount when storage is %s", async mode => {
    post.mockReset();
    const props = { workspaceId: "R5", userId: "alice", projectId: "P5", experimentId: "R5"+mode };
    vi.stubGlobal("sessionStorage", {
      getItem: () => {
        if (mode === "disabled") throw new DOMException("blocked", "SecurityError");
        return null;
      },
      removeItem: () => {},
      setItem: () => { throw new DOMException("unavailable", mode === "quota" ? "QuotaExceededError" : "SecurityError"); },
    });
    const open = () => mount(ExperimentBatch, { props });
    let w = open();
    async function tryConfirm() {
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleQuote() });
      await w.get("[data-testid=batch-quote-btn]").trigger("click");
      await flushPromises();
      post.mockRejectedValueOnce(new Error("reply lost"));
      await w.get("[data-testid=batch-confirm-btn]").trigger("click");
      await flushPromises();
    }
    try {
      await tryConfirm();
      const first = post.mock.calls[1][1];
      expect(w.find("[data-testid=batch-unresolved]").exists()).toBe(true);
      w.unmount();
      w = open();
      await flushPromises();
      const restored = w.find("[data-testid=batch-unresolved]").exists();
      await tryConfirm();
      console.log("R5 remount", mode, restored, first.request_id, post.mock.calls[3][1].request_id);
      expect(post.mock.calls[3][1]).toEqual(first);
      expect(restored).toBe(true);
    } finally {
      w.unmount();
      vi.unstubAllGlobals();
    }
  });
});

describe("6b round 5 cross-state matrix (section 3.6)", () => {
  it("isolates quota fallback across actors, list 503, remount, and late R1 response", async () => {
    const spy = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw Object.assign(new Error("QuotaExceededError"), { name: "QuotaExceededError" });
    });
    const mountAs = (userId: string) =>
      mount(ExperimentBatch, { props: { projectId: "R5MAT", experimentId: "EXP1", workspaceId: "ws1", userId } });

    const alice1 = mountAs("alice");
    await flushPromises();
    const q1 = sampleQuote({ quote_id: "a".repeat(64) });
    post.mockResolvedValueOnce({ data: q1 });
    await alice1.get("[data-testid=batch-quote-btn]").trigger("click");
    await flushPromises();

    // Lost ack for Alice R1 under full sessionStorage
    post.mockRejectedValueOnce(new Error("network drop"));
    await alice1.get("[data-testid=batch-confirm-btn]").trigger("click");
    await flushPromises();
    const aliceReq = post.mock.calls[1][1];
    alice1.unmount();

    // Bob opens the exact same experiment -> MUST NOT see Alice's pending state!
    get.mockResolvedValueOnce({ data: { batches: [] } });
    const bob = mountAs("bob");
    await flushPromises();
    expect(bob.find("[data-testid=batch-unresolved]").exists()).toBe(false);
    bob.unmount();

    // Alice reopens while list GET returns 503 -> MUST restore original request_id and retry verbatim!
    get.mockRejectedValueOnce({ response: { status: 503 } });
    const alice2 = mountAs("alice");
    try {
      await flushPromises();
      expect(alice2.find("[data-testid=batch-unresolved]").exists()).toBe(true);
      post.mockResolvedValueOnce({ data: q1 });
      await alice2.get("[data-testid=batch-quote-btn]").trigger("click");
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleBatch({ id: "ALICE_B1", request_id: aliceReq.request_id }) });
      await alice2.get("[data-testid=batch-confirm-btn]").trigger("click");
      await flushPromises();
      expect(post.mock.calls[3][1]).toEqual(aliceReq);
      expect(alice2.find("[data-testid=batch-unresolved]").exists()).toBe(false);
    } finally {
      alice2.unmount();
      spy.mockRestore();
    }
  });
});

describe("6b round 6 exact confirmation across instances", () => {
  it("late success cannot silently turn the original-ID retry into a new purchase", async () => {
    post.mockReset();
    const props = { workspaceId: "review6", userId: "alice", projectId: "P6", experimentId: "EXP6" };
    const open = () => mount(ExperimentBatch, { props });
    let w = open();
    let finish!: (value: unknown) => void;
    const original = new Promise((r) => { finish = r; });
    const quote = async () => {
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleQuote() });
      await w.get("[data-testid=batch-quote-btn]").trigger("click");
      await flushPromises();
    };
    try {
      await quote();
      post.mockReturnValueOnce(original);
      await w.get("[data-testid=batch-confirm-btn]").trigger("click");
      await flushPromises();
      const payload = post.mock.calls[1][1];
      w.unmount();
      w = open();
      await quote();
      expect(w.get("[data-testid=batch-confirm-btn]").text()).toContain("原请求 ID");
      const batch = sampleBatch({ id: "SUCCESS", request_id: payload.request_id });
      get.mockResolvedValue({ data: { batches: [batch] } });
      finish({ data: batch });
      await flushPromises();
      const button = w.find("[data-testid=batch-confirm-btn]");
      if (button.exists() && button.attributes("disabled") === undefined) {
        post.mockRejectedValueOnce(new Error("intercepted retry"));
        await button.trigger("click");
        await flushPromises();
      }
      const payloads = post.mock.calls.filter(([url]) => url.endsWith("/confirm")).map(([, body]) => body);
      console.log("R6 late success", payloads.map(x => x.request_id));
      expect(payloads.length).toBeGreaterThanOrEqual(1);
      for (const item of payloads) expect(item).toEqual(payload);
    } finally {
      w.unmount();
    }
  });

  it("switching from writable to inaccessible storage must preserve unresolved intent", async () => {
    post.mockReset();
    const props = { workspaceId: "review6", userId: "alice", projectId: "P6", experimentId: "R6-unavailable" };
    const open = () => mount(ExperimentBatch, { props });
    let w = open();
    const send = async () => {
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleQuote() });
      await w.get("[data-testid=batch-quote-btn]").trigger("click");
      await flushPromises();
      post.mockRejectedValueOnce(new Error("lost response"));
      await w.get("[data-testid=batch-confirm-btn]").trigger("click");
      await flushPromises();
    };
    try {
      await send();
      const first = post.mock.calls[1][1];
      expect(w.find("[data-testid=batch-unresolved]").exists()).toBe(true);
      w.unmount();
      const blocked = () => { throw new DOMException("blocked", "SecurityError"); };
      vi.stubGlobal("sessionStorage", { getItem: blocked, setItem: blocked, removeItem: blocked });
      w = open();
      await send();
      console.log("R6 storage transition", first.request_id, post.mock.calls[3][1].request_id);
      expect(post.mock.calls[3][1]).toEqual(first);
    } finally {
      w.unmount();
      vi.unstubAllGlobals();
    }
  });

  it("row 9: hanging late R1 across storage transitions, list 503, R2, and actor switch", async () => {
    post.mockReset();
    get.mockReset();
    const storeMap = new Map<string, string>();
    let mode: "writable" | "blocked" | "quota" = "writable";
    vi.stubGlobal("sessionStorage", {
      getItem: (k: string) => {
        if (mode === "blocked") throw new DOMException("blocked", "SecurityError");
        return storeMap.get(k) ?? null;
      },
      setItem: (k: string, v: string) => {
        if (mode === "blocked") throw new DOMException("blocked", "SecurityError");
        if (mode === "quota") throw new DOMException("quota", "QuotaExceededError");
        storeMap.set(k, v);
      },
      removeItem: (k: string) => {
        if (mode === "blocked") throw new DOMException("blocked", "SecurityError");
        storeMap.delete(k);
      },
    });
    const alice = { workspaceId: "r6m", userId: "alice", projectId: "P6M", experimentId: "EXP-R9" };
    const bob = { workspaceId: "r6m", userId: "bob", projectId: "P6M", experimentId: "EXP-R9" };
    let resolveR1!: (v: unknown) => void;
    const hangingR1 = new Promise((r) => { resolveR1 = r; });
    get.mockResolvedValue({ data: { batches: [] } });
    let w = mount(ExperimentBatch, { props: alice });
    try {
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleQuote({ quote_id: "Q-R9-1" }) });
      await w.get("[data-testid=batch-quote-btn]").trigger("click");
      await flushPromises();
      // Hang R1 in flight, write succeeded while storage was writable
      post.mockReturnValueOnce(hangingR1);
      await w.get("[data-testid=batch-confirm-btn]").trigger("click");
      await flushPromises();
      const r1Payload = post.mock.calls[1][1];
      w.unmount();

      // Switch storage to SecurityError + list returns 503, reopen as Alice
      mode = "blocked";
      get.mockRejectedValueOnce({ response: { status: 503, data: { detail: "unavailable" } } });
      w = mount(ExperimentBatch, { props: alice });
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleQuote({ quote_id: "Q-R9-1" }) });
      await w.get("[data-testid=batch-quote-btn]").trigger("click");
      await flushPromises();
      expect(w.get("[data-testid=batch-confirm-btn]").text()).toContain("原请求 ID");

      // Bob opens the same experiment: must NOT inherit Alice's pending R1!
      w.unmount();
      get.mockResolvedValue({ data: { batches: [] } });
      w = mount(ExperimentBatch, { props: bob });
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleQuote({ quote_id: "Q-R9-1" }) });
      await w.get("[data-testid=batch-quote-btn]").trigger("click");
      await flushPromises();
      expect(w.get("[data-testid=batch-confirm-btn]").text()).not.toContain("原请求 ID");

      // Switch back to Alice with writable storage, then resolve R1 late while Alice views Q-R9-1
      w.unmount();
      mode = "writable";
      w = mount(ExperimentBatch, { props: alice });
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleQuote({ quote_id: "Q-R9-1" }) });
      await w.get("[data-testid=batch-quote-btn]").trigger("click");
      await flushPromises();
      const batch1 = sampleBatch({ id: "BATCH-R9-1", request_id: r1Payload.request_id });
      get.mockResolvedValue({ data: { batches: [batch1] } });
      resolveR1({ data: batch1 });
      await flushPromises();
      // Late R1 must disarm the confirm button and display BATCH-R9-1 (no UUID swap!)
      expect(w.find("[data-testid=batch-confirm-btn]").exists()).toBe(false);
      expect(w.text()).toContain("BATCH-R9-1");

      // Now Alice explicitly starts a fresh R2 under quota exhaustion: must NOT be cleared by anything old!
      mode = "quota";
      post.mockResolvedValueOnce({ data: sampleQuote({ quote_id: "Q-R9-2" }) });
      await w.get("[data-testid=batch-quote-btn]").trigger("click");
      await flushPromises();
      post.mockRejectedValueOnce(new Error("network drop r2"));
      await w.get("[data-testid=batch-confirm-btn]").trigger("click");
      await flushPromises();
      const confirmsAfter = post.mock.calls.filter(([u]) => u.endsWith("/confirm")).map(([, b]) => b);
      const r2First = confirmsAfter[confirmsAfter.length - 1];
      expect(r2First.request_id).not.toBe(r1Payload.request_id);
      w.unmount();
      w = mount(ExperimentBatch, { props: alice });
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleQuote({ quote_id: "Q-R9-2" }) });
      await w.get("[data-testid=batch-quote-btn]").trigger("click");
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleBatch({ id: "BATCH-R9-2", request_id: r2First.request_id }) });
      await w.get("[data-testid=batch-confirm-btn]").trigger("click");
      await flushPromises();
      const r2Retry = post.mock.calls.filter(([u]) => u.endsWith("/confirm")).map(([, b]) => b).pop();
      expect(r2Retry).toEqual(r2First);
    } finally {
      w.unmount();
      vi.unstubAllGlobals();
    }
  });
});

describe("seventh independent review of batch confirmations", () => {
  it("readable again: retired R1 must not override inaccessible-store R2", async () => {
    const props = { projectId: "R7", experimentId: "storage" };
    let w = mount(ExperimentBatch, { props });
    async function lose() {
      post.mockResolvedValueOnce({ data: sampleQuote() });
      await w.get("[data-testid=batch-quote-btn]").trigger("click");
      await flushPromises();
      post.mockRejectedValueOnce(new Error("lost"));
      await w.get("[data-testid=batch-confirm-btn]").trigger("click");
      await flushPromises();
      return post.mock.calls.filter(([url]) => url.endsWith("/confirm")).map(([, b]) => b).pop();
    }
    try {
      await flushPromises();
      const r1 = await lose();
      const deny = () => { throw new DOMException("blocked", "SecurityError"); };
      vi.stubGlobal("sessionStorage", { getItem: deny, setItem: deny, removeItem: deny });
      await w.get("[data-testid=batch-reset-pending-btn]").trigger("click");
      const r2 = await lose();
      expect(r2.request_id).not.toBe(r1.request_id);
      vi.unstubAllGlobals();
      w.unmount();
      w = mount(ExperimentBatch, { props });
      await flushPromises();
      const retry = await lose();
      expect(retry).toEqual(r2);
    } finally {
      w.unmount();
      vi.unstubAllGlobals();
    }
  });

  it("late queued POST R1 must not replace a completed GET for the same batch", async () => {
    const props = { projectId: "R7", experimentId: "stale" };
    let w = mount(ExperimentBatch, { props });
    try {
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleQuote() });
      await w.get("[data-testid=batch-quote-btn]").trigger("click");
      await flushPromises();
      let reply!: (v: unknown) => void;
      post.mockReturnValueOnce(new Promise(resolve => { reply = resolve; }));
      await w.get("[data-testid=batch-confirm-btn]").trigger("click");
      await flushPromises();
      const request_id = post.mock.calls[1][1].request_id;
      const saved = sampleBatch({ request_id });
      get.mockResolvedValueOnce({ data: { batches: [saved] } });
      await w.get("[data-testid=batch-refresh-btn]").trigger("click");
      await flushPromises();
      expect(w.find("[data-testid=batch-cancel-btn]").exists()).toBe(false);
      expect(w.get("[data-testid=batch-active]").text()).toContain(saved.id);
      reply({ data: { ...saved, status: "queued", outcome: {}, settled_cny: 0, frozen_cny: saved.total_limit_cny } });
      await flushPromises();
      expect(w.find("[data-testid=batch-cancel-btn]").exists()).toBe(false);
    } finally {
      w.unmount();
    }
  });

  // §4 Row 9: storage writable -> blocked/quota -> restored x R1 retired x R2 lost ack x 503 x actor switch x late R1
  it("matrix row 9: R2 survives storage flip, 503 refresh, actor switch, and late R1", async () => {
    const store = new Map<string, string>();
    let mode: "writable" | "blocked" | "quota" = "writable";
    vi.stubGlobal("sessionStorage", {
      getItem: (k: string) => {
        if (mode === "blocked") throw new DOMException("blocked", "SecurityError");
        return store.get(k) ?? null;
      },
      setItem: (k: string, v: string) => {
        if (mode === "blocked") throw new DOMException("blocked", "SecurityError");
        if (mode === "quota") throw new DOMException("quota", "QuotaExceededError");
        store.set(k, v);
      },
      removeItem: (k: string) => {
        if (mode === "blocked") throw new DOMException("blocked", "SecurityError");
        store.delete(k);
      },
    });
    const alice = { workspaceId: "r7m", userId: "alice", projectId: "PR7M", experimentId: "ER7M" };
    const bob = { workspaceId: "r7m", userId: "bob", projectId: "PR7M", experimentId: "ER7M" };
    let resolveR1!: (v: unknown) => void;
    const hangingR1 = new Promise((r) => { resolveR1 = r; });
    get.mockResolvedValue({ data: { batches: [] } });
    let w = mount(ExperimentBatch, { props: alice });
    try {
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleQuote({ quote_id: "QM9" }) });
      await w.get("[data-testid=batch-quote-btn]").trigger("click");
      await flushPromises();
      post.mockRejectedValueOnce(new Error("r1 lost"));
      await w.get("[data-testid=batch-confirm-btn]").trigger("click");
      await flushPromises();
      const r1 = post.mock.calls.filter(([u]) => u.endsWith("/confirm")).map(([, b]) => b).pop();

      // Storage blocked: abandon R1 and create R2 (lost ack).
      mode = "blocked";
      await w.get("[data-testid=batch-reset-pending-btn]").trigger("click");
      post.mockResolvedValueOnce({ data: sampleQuote({ quote_id: "QM9" }) });
      await w.get("[data-testid=batch-quote-btn]").trigger("click");
      await flushPromises();
      post.mockRejectedValueOnce(new Error("r2 lost"));
      await w.get("[data-testid=batch-confirm-btn]").trigger("click");
      await flushPromises();
      const r2 = post.mock.calls.filter(([u]) => u.endsWith("/confirm")).map(([, b]) => b).pop();
      expect(r2.request_id).not.toBe(r1.request_id);

      // Other actor scope unaffected.
      w.unmount();
      w = mount(ExperimentBatch, { props: bob });
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleQuote({ quote_id: "QM9" }) });
      await w.get("[data-testid=batch-quote-btn]").trigger("click");
      await flushPromises();
      expect(w.get("[data-testid=batch-confirm-btn]").text()).not.toContain("原请求 ID");

      // Storage writable again + list 503 on remount + late R1 would arrive on another channel -> R2 MUST stay exact!
      w.unmount();
      mode = "writable";
      get.mockRejectedValueOnce({ response: { status: 503, data: { detail: "down" } } });
      w = mount(ExperimentBatch, { props: alice });
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleQuote({ quote_id: "QM9" }) });
      await w.get("[data-testid=batch-quote-btn]").trigger("click");
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleBatch({ id: "B-EXACT-R2", request_id: r2.request_id }) });
      await w.get("[data-testid=batch-confirm-btn]").trigger("click");
      await flushPromises();
      const retry = post.mock.calls.filter(([u]) => u.endsWith("/confirm")).map(([, b]) => b).pop();
      expect(retry).toEqual(r2);
      expect(w.get("[data-testid=batch-active]").text()).toContain("B-EXACT-R2");
    } finally {
      w.unmount();
      vi.unstubAllGlobals();
    }
  });

  // §4 Row 10: GET completed x late POST queued x polling x out-of-order batches
  it("matrix row 10: completed batch stays terminal across late POST, polling, and out-of-order lists", async () => {
    const props = { projectId: "PR7M10", experimentId: "ER7M10" };
    let w = mount(ExperimentBatch, { props });
    try {
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleQuote() });
      await w.get("[data-testid=batch-quote-btn]").trigger("click");
      await flushPromises();
      let reply!: (v: unknown) => void;
      post.mockReturnValueOnce(new Promise((r) => { reply = r; }));
      await w.get("[data-testid=batch-confirm-btn]").trigger("click");
      await flushPromises();
      const reqId = post.mock.calls.filter(([u]) => u.endsWith("/confirm")).map(([, b]) => b).pop().request_id;
      const done = sampleBatch({ id: "B10-DONE", request_id: reqId, status: "completed", settled_cny: 5.84, frozen_cny: 0 });
      get.mockResolvedValueOnce({ data: { batches: [done] } });
      await w.get("[data-testid=batch-refresh-btn]").trigger("click");
      await flushPromises();
      expect(w.find("[data-testid=batch-cancel-btn]").exists()).toBe(false);
      // Late queued POST arrives -> must NOT regress!
      reply({ data: { ...done, status: "queued", outcome: {}, settled_cny: 0, frozen_cny: 5.84 } });
      await flushPromises();
      expect(w.find("[data-testid=batch-cancel-btn]").exists()).toBe(false);
      expect(w.get("[data-testid=batch-active]").text()).toContain("5.84");
      // Next poll still returns completed; out-of-order stale running snapshot must NOT regress either.
      get.mockResolvedValueOnce({ data: { batches: [{ ...done, status: "running", outcome: { lease: { token: 1 } }, settled_cny: 0, frozen_cny: 5.84 }] } });
      await w.get("[data-testid=batch-refresh-btn]").trigger("click");
      await flushPromises();
      expect(w.find("[data-testid=batch-cancel-btn]").exists()).toBe(false);
      expect(w.get("[data-testid=batch-active]").text()).toContain("B10-DONE");
      // A newer legitimate resume generation (higher lease token) IS allowed to display.
      const resumed = sampleBatch({
        id: "B10-DONE",
        request_id: reqId,
        status: "running",
        settled_cny: 0.26,
        frozen_cny: 2.92,
        outcome: { lease: { token: 2 } },
      });
      get.mockResolvedValueOnce({ data: { batches: [resumed] } });
      await w.get("[data-testid=batch-refresh-btn]").trigger("click");
      await flushPromises();
      expect(w.get("[data-testid=batch-active]").text()).toContain("B10-DONE");
    } finally {
      w.unmount();
    }
  });
});

describe("Round 8 independent batch-state checks", () => {
  it("a new running lease loaded from a second client replaces partial_failed", async () => {
    const state = (status: string, token: number) =>
      sampleBatch({ status, outcome: { sequence: 2, lease: { token }, variants: {} } });
    get.mockResolvedValueOnce({ data: { batches: [state("partial_failed", 2)] } });
    const w = mount(ExperimentBatch, { props: { projectId: "P8", experimentId: "external" } });
    try {
      await flushPromises();
      expect(w.find("[data-testid=batch-resume-btn]").exists()).toBe(true);
      get.mockResolvedValueOnce({ data: { batches: [state("running", 3)] } });
      await w.get("[data-testid=batch-refresh-btn]").trigger("click");
      await flushPromises();
      expect(w.find("[data-testid=batch-cancel-btn]").exists()).toBe(true);
      expect(w.find("[data-testid=batch-resume-btn]").exists()).toBe(false);
    } finally { w.unmount(); }
  });

  it.each(["resume", "cancel"])("late %s POST does not replace already observed terminal state", async (op) => {
    const partial = sampleBatch({ status: op === "resume" ? "partial_failed" : "running",
      outcome: { sequence: 2, lease: { token: 2 }, variants: {} } });
    get.mockResolvedValueOnce({ data: { batches: [partial] } });
    const w = mount(ExperimentBatch, { props: { projectId: "P8", experimentId: op } });
    try {
      await flushPromises();
      let reply!: (v: unknown) => void;
      post.mockReturnValueOnce(new Promise(resolve => { reply = resolve; }));
      await w.get("[data-testid=batch-" + op + "-btn]").trigger("click");
      await flushPromises();
      const finished = sampleBatch({ status: op === "resume" ? "completed" : "cancelled",
        outcome: { sequence: 3, lease: { token: 4 }, variants: {} } });
      get.mockResolvedValueOnce({ data: { batches: [finished] } });
      await w.get("[data-testid=batch-refresh-btn]").trigger("click");
      await flushPromises();
      expect(w.find("[data-testid=batch-cancel-btn]").exists()).toBe(false);
      reply({ data: sampleBatch({ status: "running", outcome: { sequence: 2, lease: { token: 3 }, variants: {} } }) });
      await flushPromises();
      expect(w.find("[data-testid=batch-cancel-btn]").exists()).toBe(false);
    } finally { w.unmount(); }
  });

  it("a definitive 409 retires the local retry UI as well as its persisted request", async () => {
    const w = mount(ExperimentBatch, { props: { projectId: "P8", experimentId: "denied" } });
    try {
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleQuote() });
      await w.get("[data-testid=batch-quote-btn]").trigger("click");
      await flushPromises();
      post.mockRejectedValueOnce({ response: { status: 409, data: { detail: "expired quote" } } });
      await w.get("[data-testid=batch-confirm-btn]").trigger("click");
      await flushPromises();
      expect(w.text()).not.toContain("用原请求 ID 核对/重试");
    } finally { w.unmount(); }
  });

  // §4 Row 11 & 12: definitive 409 clears R1 while 503 preserves R2 across storage switch and late R1
  it("matrix row 12: definitive 409 clears only matching R1 while 503 keeps R2 intact", async () => {
    const store = new Map<string, string>();
    let blocked = false;
    vi.stubGlobal("sessionStorage", {
      getItem: (k: string) => { if (blocked) throw new DOMException("blocked", "SecurityError"); return store.get(k) ?? null; },
      setItem: (k: string, v: string) => { if (blocked) throw new DOMException("blocked", "SecurityError"); store.set(k, v); },
      removeItem: (k: string) => { if (blocked) throw new DOMException("blocked", "SecurityError"); store.delete(k); },
    });
    const props = { workspaceId: "r8m", userId: "alice", projectId: "PR8M", experimentId: "ER8M" };
    let w = mount(ExperimentBatch, { props });
    try {
      await flushPromises();
      // R1 hits 503 -> MUST retain retry UI and exact request_id
      post.mockResolvedValueOnce({ data: sampleQuote({ quote_id: "QR8-1" }) });
      await w.get("[data-testid=batch-quote-btn]").trigger("click");
      await flushPromises();
      post.mockRejectedValueOnce({ response: { status: 503, data: { detail: "down" } } });
      await w.get("[data-testid=batch-confirm-btn]").trigger("click");
      await flushPromises();
      const r1 = post.mock.calls.filter(([u]) => u.endsWith("/confirm")).map(([, b]) => b).pop();
      expect(w.text()).toContain("用原请求 ID 核对/重试");
      // R1 retry hits definitive 409 -> MUST clear retry UI and prompt re-quote
      post.mockRejectedValueOnce({ response: { status: 409, data: { detail: "conflict" } } });
      await w.get("[data-testid=batch-confirm-btn]").trigger("click");
      await flushPromises();
      expect(w.text()).not.toContain("用原请求 ID 核对/重试");
      // R2 starts under blocked storage and hits network drop -> MUST keep R2 intact
      blocked = true;
      post.mockResolvedValueOnce({ data: sampleQuote({ quote_id: "QR8-2" }) });
      await w.get("[data-testid=batch-quote-btn]").trigger("click");
      await flushPromises();
      post.mockRejectedValueOnce(new Error("drop"));
      await w.get("[data-testid=batch-confirm-btn]").trigger("click");
      await flushPromises();
      const r2 = post.mock.calls.filter(([u]) => u.endsWith("/confirm")).map(([, b]) => b).pop();
      expect(r2.request_id).not.toBe(r1.request_id);
      expect(w.text()).toContain("用原请求 ID 核对/重试");
      // Remount with storage restored -> R2 exact payload preserved!
      blocked = false;
      w.unmount();
      w = mount(ExperimentBatch, { props });
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleQuote({ quote_id: "QR8-2" }) });
      await w.get("[data-testid=batch-quote-btn]").trigger("click");
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleBatch({ id: "B-R8M-R2", request_id: r2.request_id }) });
      await w.get("[data-testid=batch-confirm-btn]").trigger("click");
      await flushPromises();
      const r2Retry = post.mock.calls.filter(([u]) => u.endsWith("/confirm")).map(([, b]) => b).pop();
      expect(r2Retry).toEqual(r2);
    } finally {
      w.unmount();
      vi.unstubAllGlobals();
    }
  });
});

describe("Round 9 definitive conflicts across the batch dialog lifetime", () => {
  it.each([409, 503])("reconciles the old response after remount (%i)", async (code) => {
    const props = { projectId: "PR9", experimentId: "R9-" + code, userId: "alice", workspaceId: "offline" };
    let reject!: (e: unknown) => void;
    const late = new Promise<never>((_, fail) => { reject = fail; });
    let w = mount(ExperimentBatch, { props });
    const quote = async () => {
      post.mockResolvedValueOnce({ data: sampleQuote() });
      await w.get("[data-testid=batch-quote-btn]").trigger("click");
      await flushPromises();
    };
    try {
      await flushPromises();
      await quote();
      post.mockReturnValueOnce(late);
      await w.get("[data-testid=batch-confirm-btn]").trigger("click");
      await flushPromises();
      const sent = post.mock.calls.find(([u]) => u.endsWith("/confirm"))![1];
      w.unmount();
      w = mount(ExperimentBatch, { props });
      await flushPromises();
      await quote();
      expect(w.get("[data-testid=batch-confirm-btn]").text()).toContain("用原请求 ID");
      reject({ isAxiosError: true, response: { status: code, data: { detail: code === 409 ? "expired quote" : "retry later" } } });
      await flushPromises();
      await w.get("[data-testid=batch-refresh-btn]").trigger("click");
      await flushPromises();
      if (code === 409) {
        expect.soft(w.find("[data-testid=batch-unresolved]").exists()).toBe(false);
        expect(w.get("[data-testid=batch-error]").text()).toContain("expired quote");
        expect(w.get("[data-testid=batch-error]").text()).toContain("重新报价");
        expect(w.text()).not.toContain("用原请求 ID");
      } else {
        expect(w.get("[data-testid=batch-confirm-btn]").text()).toContain("用原请求 ID");
        post.mockResolvedValueOnce({ data: sampleBatch({ request_id: sent.request_id }) });
        await w.get("[data-testid=batch-confirm-btn]").trigger("click");
        await flushPromises();
        expect(post.mock.calls.filter(([u]) => u.endsWith("/confirm")).map(([, b]) => b)).toEqual([sent, sent]);
      }
    } finally {
      w.unmount();
    }
  });
});

describe("Round 10 — quote, cancellation and request ownership", () => {
  const wrap = (experimentId: string) => mount(ExperimentBatch, { props:{projectId:"CUP6R10",experimentId} });
  const running = (cancel_requested = false, request_id = "r10") =>
    sampleBatch({request_id, status:"running", settled_cny:0, released_cny:0, frozen_cny:3.46,
      outcome:{cancel_requested, lease:{token:1},variants:{}}, actions:[]});

  it("allows cancel after exact GET acknowledgement even while confirm POST is pending", async () => {
    const w = wrap("R10GET");
    try {
      await flushPromises();
      post.mockResolvedValueOnce({data:sampleQuote()});
      await w.get("[data-testid=batch-quote-btn]").trigger("click");
      await flushPromises();
      post.mockReturnValueOnce(new Promise(() => {}));
      await w.get("[data-testid=batch-confirm-btn]").trigger("click");
      await flushPromises();
      const rid = post.mock.calls[1][1].request_id;
      get.mockResolvedValueOnce({data:{batches:[running(false, rid)]}});
      await w.get("[data-testid=batch-refresh-btn]").trigger("click");
      await flushPromises();
      expect(w.get("[data-testid=batch-notice]").text()).toContain("已核对批次 BATCH1");
      expect(w.find("[data-testid=batch-confirm-btn]").exists()).toBe(false);
      expect(w.get("[data-testid=batch-cancel-btn]").attributes("disabled")).toBeUndefined();
    } finally { w.unmount(); }
  });

  for (const scenario of ["still running", "already completed"]) {
    it("never announces released funds when cancel returns " + scenario + " and zero release", async () => {
      get.mockResolvedValueOnce({data:{batches:[running()]}});
      const w = wrap("R10CANCEL");
      try {
        await flushPromises();
        const reply = scenario === "still running" ? running(true) :
          sampleBatch({request_id:"r10",outcome:{lease:{token:1},variants:{}}});
        post.mockResolvedValueOnce({data:reply});
        await w.get("[data-testid=batch-cancel-btn]").trigger("click");
        await flushPromises();
        const summary = w.get("[data-testid=batch-active]").text();
        expect(summary).toContain("已释放 ¥0.00");
        expect(summary).toContain(scenario === "still running" ? "冻结中 ¥3.46" : "已结算 ¥3.46");
        expect(w.text()).not.toContain("未开始动作已释放额度");
      } finally { w.unmount(); }
    });
  }

  it("keeps polling running batch after a single transient 503", async () => {
    vi.useFakeTimers({toFake:["setTimeout","clearTimeout"]});
    get.mockResolvedValueOnce({data:{batches:[running()]}})
      .mockRejectedValueOnce({response:{status:503,data:{detail:"offline"}}})
      .mockResolvedValue({data:{batches:[sampleBatch({request_id:"r10"})]}});
    const w = wrap("R10POLL");
    try {
      await flushPromises();
      await vi.advanceTimersByTimeAsync(1100);
      await flushPromises();
      expect(w.get("[data-testid=batch-error]").text()).toContain("读取批次记录失败");
      await vi.advanceTimersByTimeAsync(30000);
      await flushPromises();
      expect(get.mock.calls.length).toBeGreaterThan(2);
      expect(w.get("[data-testid=batch-active]").text()).toContain("已结算 ¥3.46");
      expect(w.find("[data-testid=batch-error]").exists()).toBe(false);
    } finally { w.unmount(); vi.useRealTimers(); }
  });

  it("does not report R as silent when A/B inherited the same G1 C music", async () => {
    const w = wrap("R10BGM");
    try {
      await flushPromises();
      // G2 quote format. R is G1 C with 0.30 BGM, control itself lacks a bgm field.
      const q = sampleQuote();
      const music = {filename:"chill_warm_pad.mp3",volume_ratio:0.30};
      const reused_items = [{kind:"bgm",filename:music.filename,inherited:true}];
      post.mockResolvedValueOnce({data:sampleQuote({variants:{
        A:{...q.variants.A,bgm:music,reused_items},
        B:{...q.variants.B,bgm:music,reused_items},
        C:{...q.variants.C,bgm:{...music,volume_ratio:0.18}},
      }})});
      await w.get("[data-testid=batch-quote-btn]").trigger("click");
      await flushPromises();
      const cells = w.get("[data-testid=batch-quote-box]").findAll("tbody tr td:last-child").map(td=>td.text());
      expect(cells.slice(1).every(s => s.includes(music.filename))).toBe(true);
      expect(cells[0]).not.toBe("无");
    } finally { w.unmount(); }
  });
});

describe("6b confirmation, cancellation, polling and quote evidence", () => {
  const projectId = "CUP6R10GUARDS";
  const open = (experimentId: string) => mount(ExperimentBatch, { props: { projectId, experimentId } });
  type Dialog = ReturnType<typeof open>;
  const click = async (w: Dialog, action: string) => {
    await w.get(`[data-testid=batch-${action}-btn]`).trigger("click");
    await flushPromises();
  };
  const active = (request_id: string, cancel_requested = false) => sampleBatch({
    request_id, status: "running", settled_cny: 0, released_cny: 0, frozen_cny: 3.46,
    outcome: { cancel_requested, lease: { token: 1 }, variants: {} }, actions: [],
  });

  it.each(["ok", "409", "503"])("keeps the exact GET result across cancellation and late POST %s", async mode => {
    const w = open("R10LATE" + mode);
    try {
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleQuote() });
      await click(w, "quote");
      let finish!: () => void;
      post.mockImplementationOnce(() => new Promise((resolve, reject) => {
        finish = () => mode === "ok"
          ? resolve({ data: active(rid) })
          : reject({ response: { status: Number(mode), data: { detail: "old confirmation" } } });
      }));
      await click(w, "confirm");
      const rid = post.mock.calls[1][1].request_id;
      get.mockResolvedValueOnce({ data: { batches: [active("another-request")] } });
      await click(w, "refresh");
      expect(w.get("[data-testid=batch-cancel-btn]").attributes("disabled")).toBeDefined();
      expect(w.get("[data-testid=batch-confirm-btn]").attributes("disabled")).toBeDefined();
      get.mockResolvedValueOnce({ data: { batches: [active(rid)] } });
      await click(w, "refresh");
      expect(w.get("[data-testid=batch-cancel-btn]").attributes("disabled")).toBeUndefined();
      post.mockResolvedValueOnce({ data: active(rid, true) });
      await click(w, "cancel");
      expect(post.mock.calls[2][0]).toMatch(/\/cancel$/);
      expect(post.mock.calls[2][2].timeout).toBeGreaterThan(30_000);
      expect(w.get("[data-testid=batch-notice]").text()).toContain("取消请求");
      get.mockResolvedValueOnce({ data: { batches: [sampleBatch({
        request_id: rid, status: "cancelled", settled_cny: 0.26, released_cny: 3.20,
        outcome: { cancel_requested: true, lease: { token: 2 } },
      })] } });
      await click(w, "refresh");
      expect(w.get("[data-testid=batch-notice]").text()).toContain("¥3.20");
      const notice = w.get("[data-testid=batch-notice]").text();
      finish();
      await flushPromises();
      expect(w.get("[data-testid=batch-notice]").text()).toBe(notice);
      expect(w.get("[data-testid=batch-active]").text()).toContain("已取消");
      expect(w.find("[data-testid=batch-error]").exists()).toBe(false);
      expect(w.find("[data-testid=batch-unresolved]").exists()).toBe(false);
    } finally { w.unmount(); }
  });

  it("does not consume a fresh identical quote after the old dialog is reconciled by GET", async () => {
    const a = open("R10REOPEN");
    let finish!: (value: unknown) => void;
    await flushPromises();
    post.mockResolvedValueOnce({ data: sampleQuote() });
    await click(a, "quote");
    post.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    await click(a, "confirm");
    const rid = post.mock.calls[1][1].request_id;
    a.unmount();
    const done = sampleBatch({ request_id: rid });
    get.mockResolvedValueOnce({ data: { batches: [done] } });
    const b = open("R10REOPEN");
    try {
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleQuote() });
      await click(b, "quote");
      finish({ data: active(rid) });
      await flushPromises();
      expect(b.get("[data-testid=batch-confirm-btn]").attributes("disabled")).toBeUndefined();
      expect(b.get("[data-testid=batch-active]").text()).toContain("已完成");
      expect(b.find("[data-testid=batch-unresolved]").exists()).toBe(false);
    } finally { b.unmount(); }
  });

  it("reports the change in released amount since cancellation, not historical release", async () => {
    const batch = { ...active("same"), frozen_cny: 3.06, released_cny: 0.40 };
    get.mockResolvedValueOnce({ data: { batches: [batch] } });
    const w = open("R10DELTA");
    try {
      await flushPromises();
      post.mockResolvedValueOnce({ data: { ...batch, status: "unverified", released_cny: 0.41, frozen_cny: 0, unverified_cny: 3.05 } });
      await click(w, "cancel");
      const notice = w.get("[data-testid=batch-notice]").text();
      expect(notice).toContain("待核实");
      expect(notice).toContain("¥0.01");
      expect(notice).not.toContain("¥0.41");
      expect(w.get("[data-testid=batch-active]").text()).toContain("已释放 ¥0.41");
    } finally { w.unmount(); }
  });

  it("backs off repeated polling failures, resets on manual refresh and exits on scope change", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    const tick = async (ms: number) => {
      await vi.advanceTimersByTimeAsync(ms);
      await flushPromises();
    };
    const reply = { data: { batches: [active("running")] } };
    get.mockResolvedValueOnce(reply).mockRejectedValue(new Error("offline"));
    const w = open("R10BACKOFF");
    try {
      await flushPromises();
      await tick(1000);
      expect(get).toHaveBeenCalledTimes(2);
      await tick(1999);
      expect(get).toHaveBeenCalledTimes(2);
      await tick(1);
      expect(get).toHaveBeenCalledTimes(3);
      await tick(4000 + 8000 + 16000 + 16000);
      expect(get).toHaveBeenCalledTimes(7);
      get.mockResolvedValue(reply);
      await click(w, "refresh");
      expect(w.find("[data-testid=batch-error]").exists()).toBe(false);
      await tick(1000);
      expect(get).toHaveBeenCalledTimes(9);
      get.mockResolvedValue({ data: { batches: [] } });
      await w.setProps({ userId: "another" });
      await tick(30_000);
      expect(get).toHaveBeenCalledTimes(10);
      expect(w.find("[data-testid=batch-active]").exists()).toBe(false);
    } finally { w.unmount(); vi.useRealTimers(); }
  });

  it("does not erase a cancellation error when a later list refresh succeeds", async () => {
    const reply = { data: { batches: [active("running")] } };
    get.mockResolvedValue(reply);
    const w = open("R10ERROR");
    try {
      await flushPromises();
      post.mockRejectedValueOnce({ isAxiosError: true, response: { status: 409, data: { detail: "取消未生效" } } });
      await click(w, "cancel");
      get.mockRejectedValueOnce(new Error("offline"));
      await click(w, "refresh");
      await click(w, "refresh");
      expect(w.get("[data-testid=batch-error]").text()).toContain("取消未生效");
      expect(w.text()).not.toContain("读取批次记录失败");
    } finally { w.unmount(); }
  });

  it("distinguishes a silent reference from missing evidence and shows inherited track volumes", async () => {
    const w = open("R10MUSIC");
    try {
      await flushPromises();
      const q = sampleQuote();
      const bgm = { filename: "chill_warm_pad.mp3", volume_ratio: 0.30 };
      for (const [control, expected] of [
        [q.control, "未知"], [{ ...q.control, bgm: null }, "无"], [{ ...q.control, bgm }, "chill_warm_pad.mp3 · 30%"],
      ] as const) {
        post.mockResolvedValueOnce({ data: sampleQuote({ control, variants: {
          A: { ...q.variants.A, bgm }, B: { ...q.variants.B, bgm },
          C: { ...q.variants.C, bgm: { ...bgm, volume_ratio: 0.18 } },
        } }) });
        await click(w, "quote");
        const tracks = w.get("[data-testid=batch-quote-box]").findAll("tbody tr td:last-child").map(td => td.text());
        expect(tracks).toEqual([expected, "chill_warm_pad.mp3 · 30%", "chill_warm_pad.mp3 · 30%", "chill_warm_pad.mp3 · 18%"]);
      }
    } finally { w.unmount(); }
  });

  it("preserves the latest settlement while a historical charge needs verification", async () => {
    const batch = sampleBatch();
    const history = {
      ...batch.actions[0], owner_label: "B", state: "done",
      receipt: { history_billing_conflict: true, attempts: [{ billing_proof: "conflict" }] },
    };
    get.mockResolvedValueOnce({ data: { batches: [{ ...batch, actions: [history] }] } });
    const w = open("R10HISTORY");
    try {
      await flushPromises();
      const warning = w.get("[data-testid=batch-history-conflict]").text();
      expect(warning).toContain("B · 视频");
      expect(warning).toContain("历史计费回执冲突");
      expect(warning).not.toContain("已扣");
      expect(w.get("[data-testid=batch-active]").text()).toContain("已结算 ¥3.46");
      get.mockResolvedValueOnce({ data: { batches: [batch] } });
      await click(w, "refresh");
      expect(w.find("[data-testid=batch-history-conflict]").exists()).toBe(false);
    } finally { w.unmount(); }
  });

  it("unlocks a remounted retry after GET even if both confirm requests are still in flight", async () => {
    const a = open("R10DUAL");
    let resolve!: (value: unknown) => void, reject!: (reason: unknown) => void;
    await flushPromises();
    post.mockResolvedValueOnce({ data: sampleQuote() });
    await click(a, "quote");
    post.mockReturnValueOnce(new Promise(r => { resolve = r; }));
    await click(a, "confirm");
    const req = post.mock.calls[1][1];
    a.unmount();
    const b = open("R10DUAL");
    try {
      await flushPromises();
      post.mockResolvedValueOnce({ data: sampleQuote() });
      await click(b, "quote");
      post.mockReturnValueOnce(new Promise((_, r) => { reject = r; }));
      await click(b, "confirm");
      expect(post.mock.calls[3][1]).toEqual(req);
      const state = active(req.request_id);
      get.mockResolvedValueOnce({ data: { batches: [state] } });
      await click(b, "refresh");
      expect(b.get("[data-testid=batch-cancel-btn]").attributes("disabled")).toBeUndefined();
      post.mockResolvedValueOnce({ data: { ...state, status: "cancelled", frozen_cny: 0, released_cny: 3.46 } });
      await click(b, "cancel");
      reject({ isAxiosError: true, response: { status: 409, data: { detail: "late" } } });
      resolve({ data: state });
      await flushPromises();
      expect(b.get("[data-testid=batch-notice]").text()).toContain("新增释放 ¥3.46");
      expect(b.get("[data-testid=batch-active]").text()).toContain("已取消");
      expect(b.find("[data-testid=batch-unresolved]").exists()).toBe(false);
      expect(b.find("[data-testid=batch-error]").exists()).toBe(false);
    } finally { b.unmount(); }
  });
});
