import { AxiosError, type AxiosAdapter } from "axios";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import client from "@/api/client";
import { setWebToken } from "@/api/token";

const expired = vi.fn();
beforeEach(() => {
  setWebToken("first");
  window.addEventListener("auth:required", expired);
  vi.spyOn(console, "error").mockImplementation(() => {});
});
afterEach(() => {
  window.removeEventListener("auth:required", expired);
  expired.mockClear();
  setWebToken("");
  vi.restoreAllMocks();
});

// Let Axios dispatch the actual request interceptors, then hold only the adapter.
async function delayed401(url = "/api/v1/web/commercial/orders/O1/media/confirm") {
  let start!: () => void, finish!: () => void;
  const dispatched = new Promise<void>(resolve => { start = resolve; });
  const waiting = new Promise<void>(resolve => { finish = resolve; });
  const adapter: AxiosAdapter = async config => {
    start();
    await waiting;
    throw new AxiosError("expired", AxiosError.ERR_BAD_REQUEST, config, null, {
      config, status: 401, statusText: "Unauthorized", headers: {}, data: {},
    });
  };
  const request = client.post(url, null, { adapter });
  await dispatched;
  return async () => {
    finish();
    await expect(request).rejects.toMatchObject({ response: { status: 401 } });
  };
}

it.each(["first", "second"])("rejects a late 401 only for the original caller after login as %s", async next => {
  const previous = await delayed401();
  setWebToken("");
  setWebToken(next);
  const current = await delayed401();
  await previous();
  expect(expired).not.toHaveBeenCalled();
  await current();
  expect(expired).toHaveBeenCalledOnce();
});

it("ignores an old 401 after a change to the login shared across tabs", async () => {
  const previous = await delayed401();
  localStorage.setItem("web_workbench_token", "another");
  await previous();
  expect(expired).not.toHaveBeenCalled();
});

it("keeps a login rejection local to the form", async () => {
  const login = await delayed401("/api/v1/web/auth/login");
  await login();
  expect(expired).not.toHaveBeenCalled();
});
