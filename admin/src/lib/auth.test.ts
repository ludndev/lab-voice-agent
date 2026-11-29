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
import { EMPTY_KEY_MESSAGE, SESSION_ENDED_MESSAGE, createAuthController } from "@/lib/auth";
import { NETWORK_ERROR_MESSAGE } from "@/lib/problem";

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

  it("restores a key from sessionStorage", () => {
    session.setItem(ADMIN_KEY_STORAGE_KEY, "stored");
    const auth = createAuthController({ validate: ok });
    auth.init();
    expect(auth.getState().status).toBe("authenticated");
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
    expect(auth.getState()).toEqual({ status: "anonymous" });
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
    expect(auth.getState()).toEqual({ status: "anonymous", notice: SESSION_ENDED_MESSAGE });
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
