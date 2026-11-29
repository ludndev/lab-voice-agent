import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  ADMIN_KEY_STORAGE_KEY,
  clearAdminKey,
  createApiClient,
  getAdminKey,
  resetAdminKeyForTests,
  setAdminKey,
} from "@/lib/api";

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

beforeEach(() => {
  session = new MemoryStorage();
  vi.stubGlobal("sessionStorage", session);
  resetAdminKeyForTests();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("admin key holder", () => {
  it("is empty by default", () => {
    expect(getAdminKey()).toBeUndefined();
  });

  it("keeps the key in memory and in sessionStorage", () => {
    setAdminKey("k1");
    expect(getAdminKey()).toBe("k1");
    expect(session.getItem(ADMIN_KEY_STORAGE_KEY)).toBe("k1");
  });

  it("restores the key after a reload", () => {
    session.setItem(ADMIN_KEY_STORAGE_KEY, "k2");
    expect(getAdminKey()).toBe("k2");
  });

  it("clears memory and storage", () => {
    setAdminKey("k3");
    clearAdminKey();
    expect(getAdminKey()).toBeUndefined();
    expect(session.getItem(ADMIN_KEY_STORAGE_KEY)).toBeNull();
  });

  it("still works when storage throws", () => {
    const broken = {
      getItem: () => {
        throw new Error("blocked");
      },
      setItem: () => {
        throw new Error("blocked");
      },
      removeItem: () => {
        throw new Error("blocked");
      },
    };
    vi.stubGlobal("sessionStorage", broken);
    expect(getAdminKey()).toBeUndefined();
    setAdminKey("k4");
    expect(getAdminKey()).toBe("k4");
    clearAdminKey();
    expect(getAdminKey()).toBeUndefined();
  });
});

describe("api client", () => {
  it("sends the Bearer header only when a key is set", async () => {
    const seen: Array<string | null> = [];
    const fetchMock = async (request: Request) => {
      seen.push(request.headers.get("Authorization"));
      return Response.json({ status: "ok" });
    };
    const client = createApiClient("https://api.test");
    // createClient reads `fetch` per call from options: pass it through the request options.
    await client.GET("/healthz", { fetch: fetchMock });
    setAdminKey("secret-key");
    await client.GET("/healthz", { fetch: fetchMock });
    expect(seen).toEqual([null, "Bearer secret-key"]);
  });
});
