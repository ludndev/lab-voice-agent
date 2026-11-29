import { afterEach, describe, expect, it, vi } from "vitest";
import { DEFAULT_CONFIG, loadConfig, parseConfig, resetConfigForTests } from "@/lib/config";

afterEach(() => {
  resetConfigForTests();
  vi.unstubAllGlobals();
});

describe("parseConfig", () => {
  it("keeps a string apiBaseUrl without trailing slash", () => {
    expect(parseConfig({ apiBaseUrl: "https://api.example.com/" })).toEqual({
      apiBaseUrl: "https://api.example.com",
    });
    expect(parseConfig({ apiBaseUrl: "" })).toEqual({ apiBaseUrl: "" });
  });

  it("falls back to same origin on anything invalid", () => {
    for (const raw of [null, 3, "x", [], {}, { apiBaseUrl: 3 }]) {
      expect(parseConfig(raw)).toEqual(DEFAULT_CONFIG);
    }
  });
});

describe("loadConfig", () => {
  it("fetches /config.json once", async () => {
    const fetchMock = vi.fn(async () => Response.json({ apiBaseUrl: "https://a.test" }));
    vi.stubGlobal("fetch", fetchMock);
    expect(await loadConfig()).toEqual({ apiBaseUrl: "https://a.test" });
    await loadConfig();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledWith("/config.json", { cache: "no-store" });
  });

  it("uses same origin when the file is missing or the request fails", async () => {
    vi.stubGlobal("fetch", async () => new Response("nope", { status: 404 }));
    expect(await loadConfig()).toEqual(DEFAULT_CONFIG);
    resetConfigForTests();
    vi.stubGlobal("fetch", async () => {
      throw new TypeError("offline");
    });
    expect(await loadConfig()).toEqual(DEFAULT_CONFIG);
  });
});
