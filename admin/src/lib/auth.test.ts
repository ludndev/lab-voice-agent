import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  ADMIN_KEY_STORAGE_KEY,
  checkAdminKey,
  createApiClient,
  getAdminKey,
  resetAdminKeyForTests,
  setAdminKey,
  setUnauthorizedHandler,
} from "@/lib/api";
import {
  EMPTY_KEY_MESSAGE,
  OFFLINE_WARNING,
  SESSION_ENDED_MESSAGE,
  createAuthController,
} from "@/lib/auth";
import { INVALID_KEY_FORMAT_MESSAGE, NETWORK_ERROR_MESSAGE } from "@/lib/problem";

class MemoryStorage {
  data = new Map<string, string>();
  getItem(key: string): string | null {
    return this.data.get(key) ?? null;
  }
  setItem(key: string, value: string): void {
    this.data.set(key, value);
  }
  removeItem(key: string): void {
    this.data.delete(key);
  }
}

let session: MemoryStorage;
let local: MemoryStorage;
let localSet: ReturnType<typeof vi.spyOn>;

beforeEach(() => {
  session = new MemoryStorage();
  local = new MemoryStorage();
  localSet = vi.spyOn(local, "setItem");
  vi.stubGlobal("sessionStorage", session);
  vi.stubGlobal("localStorage", local);
  resetAdminKeyForTests();
});

afterEach(() => {
  setUnauthorizedHandler(undefined);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const ok = async () => ({ ok: true }) as const;

describe("auth controller", () => {
  it("starts in loading, then anonymous without a stored key", () => {
    const auth = createAuthController({ validate: ok });
    expect(auth.getState()).toEqual({ status: "loading" });
    auth.init();
    expect(auth.getState()).toEqual({ status: "anonymous" });
  });

  it("restores a valid key from sessionStorage after a background check", async () => {
    session.setItem(ADMIN_KEY_STORAGE_KEY, "stored");
    const validate = vi.fn(ok);
    const auth = createAuthController({ validate });
    auth.init();
    expect(auth.getState().status).toBe("loading");
    await vi.waitFor(() => expect(auth.getState().status).toBe("authenticated"));
    expect(validate).toHaveBeenCalledWith("stored");
    expect(auth.getState().warning).toBeUndefined();
    expect(auth.getState().focus).toBeUndefined();
  });

  it("logs out when the restored key was revoked", async () => {
    session.setItem(ADMIN_KEY_STORAGE_KEY, "revoked");
    const auth = createAuthController({
      validate: async () => ({ ok: false, reason: "unauthorized", message: "refusée" }),
    });
    auth.init();
    await vi.waitFor(() => expect(auth.getState().status).toBe("anonymous"));
    expect(auth.getState().notice).toBe(SESSION_ENDED_MESSAGE);
    expect(getAdminKey()).toBeUndefined();
    expect(session.getItem(ADMIN_KEY_STORAGE_KEY)).toBeNull();
  });

  it("keeps the session with a warning when the API is unreachable on restore", async () => {
    session.setItem(ADMIN_KEY_STORAGE_KEY, "offline");
    const auth = createAuthController({
      validate: async () => ({ ok: false, reason: "network", message: NETWORK_ERROR_MESSAGE }),
    });
    auth.init();
    await vi.waitFor(() => expect(auth.getState().status).toBe("authenticated"));
    expect(auth.getState().warning).toBe(OFFLINE_WARNING);
    expect(getAdminKey()).toBe("offline");
  });

  it("ignores a late restore answer after a logout", async () => {
    session.setItem(ADMIN_KEY_STORAGE_KEY, "slow");
    let release: (check: { ok: true }) => void = () => {};
    const auth = createAuthController({
      validate: () => new Promise((resolve) => (release = resolve)),
    });
    auth.init();
    auth.logout();
    release({ ok: true });
    await Promise.resolve();
    expect(auth.getState().status).toBe("anonymous");
  });

  it("sends one validation request for two quick submits", async () => {
    let release: (check: { ok: true }) => void = () => {};
    const validate = vi.fn(() => new Promise<{ ok: true }>((resolve) => (release = resolve)));
    const auth = createAuthController({ validate });
    auth.init();
    const first = auth.login("k");
    const second = auth.login("k");
    release({ ok: true });
    expect(await first).toEqual({ ok: true });
    expect(await second).toEqual({ ok: true });
    expect(validate).toHaveBeenCalledTimes(1);
  });

  it("accepts a new login after a rejected one (no stale pending result)", async () => {
    const validate = vi.fn(ok);
    const auth = createAuthController({ validate });
    auth.init();
    expect(await auth.login("clé")).toMatchObject({ ok: false });
    expect(await auth.login("good")).toEqual({ ok: true });
    expect(validate).toHaveBeenCalledTimes(1);
  });

  it("rejects a non-ASCII key before any request, without echoing it", async () => {
    const validate = vi.fn(ok);
    const auth = createAuthController({ validate });
    auth.init();
    const result = await auth.login("clé-secrète-é");
    expect(result).toEqual({ ok: false, message: INVALID_KEY_FORMAT_MESSAGE });
    expect(JSON.stringify(result)).not.toContain("secrète");
    expect(validate).not.toHaveBeenCalled();
  });

  it("asks for focus on the content after a login and on the key field after a logout", async () => {
    const auth = createAuthController({ validate: ok });
    auth.init();
    await auth.login("k");
    expect(auth.getState().focus).toBe("main");
    auth.logout();
    expect(auth.getState().focus).toBe("key");
  });

  it("stores the key after validation, never in localStorage", async () => {
    const validate = vi.fn(ok);
    const auth = createAuthController({ validate });
    auth.init();
    expect(await auth.login("  good-key ")).toEqual({ ok: true });
    expect(validate).toHaveBeenCalledWith("good-key");
    expect(getAdminKey()).toBe("good-key");
    expect(session.getItem(ADMIN_KEY_STORAGE_KEY)).toBe("good-key");
    expect(localSet).not.toHaveBeenCalled();
    expect(local.data.size).toBe(0);
    expect(JSON.stringify(auth.getState())).not.toContain("good-key");
  });

  it("rejects an empty key without calling the API", async () => {
    const validate = vi.fn(ok);
    const auth = createAuthController({ validate });
    auth.init();
    expect(await auth.login("   ")).toEqual({ ok: false, message: EMPTY_KEY_MESSAGE });
    expect(validate).not.toHaveBeenCalled();
  });

  it("keeps the user anonymous and stores nothing when validation fails", async () => {
    const auth = createAuthController({
      validate: async () => ({ ok: false, reason: "unauthorized", message: "refusée" }),
    });
    auth.init();
    expect(await auth.login("bad")).toEqual({ ok: false, message: "refusée" });
    expect(auth.getState().status).toBe("anonymous");
    expect(getAdminKey()).toBeUndefined();
    expect(session.data.size).toBe(0);
  });

  it("logout clears memory and sessionStorage", async () => {
    const auth = createAuthController({ validate: ok });
    auth.init();
    await auth.login("k");
    auth.logout();
    expect(auth.getState()).toEqual({ status: "anonymous", focus: "key" });
    expect(getAdminKey()).toBeUndefined();
    expect(session.getItem(ADMIN_KEY_STORAGE_KEY)).toBeNull();
  });

  it("notifies subscribers", async () => {
    const auth = createAuthController({ validate: ok });
    const listener = vi.fn();
    const off = auth.subscribe(listener);
    auth.init();
    await auth.login("k");
    expect(listener).toHaveBeenCalledTimes(2);
    off();
    auth.logout();
    expect(listener).toHaveBeenCalledTimes(2);
  });

  it("logs out with a message on a 401 at runtime", async () => {
    const auth = createAuthController({ validate: ok });
    auth.init();
    await auth.login("k");
    const client = createApiClient("https://api.test");
    const res = await client.GET("/v1/status", {
      fetch: async () => Response.json({ code: "unauthorized" }, { status: 401 }),
    });
    expect(res.response.status).toBe(401);
    expect(auth.getState()).toEqual({ status: "anonymous", notice: SESSION_ENDED_MESSAGE, focus: "key" });
    expect(getAdminKey()).toBeUndefined();
    expect(session.getItem(ADMIN_KEY_STORAGE_KEY)).toBeNull();
  });
});

describe("checkAdminKey", () => {
  it("accepts a 200 and sends the Bearer to /v1/status", async () => {
    const seen: Request[] = [];
    const result = await checkAdminKey("https://api.test", "abc", async (request) => {
      seen.push(request);
      return Response.json({});
    });
    expect(result).toEqual({ ok: true });
    expect(seen[0]?.url).toBe("https://api.test/v1/status");
    expect(seen[0]?.headers.get("Authorization")).toBe("Bearer abc");
  });

  it("maps 401 to a message that does not echo the key", async () => {
    const handler = vi.fn();
    setUnauthorizedHandler(handler);
    const result = await checkAdminKey("https://api.test", "super-secret", async () =>
      Response.json({ code: "unauthorized", detail: "Missing or invalid bearer token." }, { status: 401 }),
    );
    expect(result).toMatchObject({ ok: false, reason: "unauthorized" });
    expect(JSON.stringify(result)).not.toContain("super-secret");
    expect(handler).not.toHaveBeenCalled();
  });

  it("refuses a non-ASCII key without calling fetch (Headers would throw)", async () => {
    const fetchImpl = vi.fn();
    const result = await checkAdminKey("https://api.test", "clé", fetchImpl);
    expect(result).toEqual({ ok: false, reason: "invalid_format", message: INVALID_KEY_FORMAT_MESSAGE });
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it("reports a network error distinctly", async () => {
    const result = await checkAdminKey("https://api.test", "k", async () => {
      throw new TypeError("Failed to fetch");
    });
    expect(result).toEqual({ ok: false, reason: "network", message: NETWORK_ERROR_MESSAGE });
  });

  it("reports a server error distinctly", async () => {
    const result = await checkAdminKey("https://api.test", "k", async () => new Response("boom", { status: 500 }));
    expect(result).toMatchObject({ ok: false, reason: "server" });
  });
});

describe("Bearer scope", () => {
  it("attaches the key only to the configured API origin", async () => {
    setAdminKey("scoped");
    const client = createApiClient("https://api.test");
    const seen: Array<string | null> = [];
    const fetchMock = async (request: Request) => {
      seen.push(request.headers.get("Authorization"));
      return Response.json({});
    };
    await client.GET("/v1/status", { fetch: fetchMock, baseUrl: "https://api.test/" });
    await client.GET("/v1/status", { fetch: fetchMock, baseUrl: "https://evil.test" });
    await client.GET("/v1/status", { fetch: fetchMock, baseUrl: "https://api.test.evil.test" });
    expect(seen).toEqual(["Bearer scoped", null, null]);
  });

  it("does not trigger the 401 handler for a request without the key", async () => {
    const handler = vi.fn();
    setUnauthorizedHandler(handler);
    const client = createApiClient("https://api.test");
    await client.GET("/v1/status", { fetch: async () => new Response("{}", { status: 401 }) });
    expect(handler).not.toHaveBeenCalled();
  });
});
