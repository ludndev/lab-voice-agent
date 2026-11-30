import { describe, expect, it } from "vitest";
import { exchangeJoinKey, parseRetryAfter } from "@/lib/join/exchange";

const OK_BODY = {
  livekit_url: "wss://lk.example.org",
  token: "T0KEN",
  identity: "user-01HZX",
  room: "call-01HZX",
  expires_in: 300,
};

function json(status: number, body: unknown, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": status >= 400 ? "application/problem+json" : "application/json", ...headers },
  });
}

describe("exchangeJoinKey", () => {
  it("posts the key in the body of a public request", async () => {
    const seen: Request[] = [];
    const result = await exchangeJoinKey("https://api.example.org", "01HZX", "s3cret-key", async (request) => {
      seen.push(request.clone());
      return json(200, OK_BODY);
    });
    expect(result).toEqual({
      ok: true,
      credentials: {
        livekitUrl: "wss://lk.example.org",
        token: "T0KEN",
        identity: "user-01HZX",
        room: "call-01HZX",
        expiresInS: 300,
      },
    });
    const request = seen[0];
    expect(request?.method).toBe("POST");
    expect(request?.url).toBe("https://api.example.org/v1/calls/01HZX/join");
    expect(request?.url).not.toContain("s3cret-key");
    expect(request?.headers.has("authorization")).toBe(false);
    expect(request?.credentials).toBe("omit");
    expect(request?.referrerPolicy).toBe("no-referrer");
    expect(request?.cache).toBe("no-store");
    expect(await request?.json()).toEqual({ key: "s3cret-key" });
  });

  it("maps 410 to the single 'gone' failure", async () => {
    const result = await exchangeJoinKey("http://localhost", "a", "b", async () => json(410, { code: "join_gone", detail: "secret server text" }));
    expect(result).toEqual({ ok: false, kind: "link_gone" });
  });

  it("maps 429 and reads Retry-After", async () => {
    const result = await exchangeJoinKey("http://localhost", "a", "b", async () =>
      json(429, { code: "too_many_requests" }, { "retry-after": "17" }),
    );
    expect(result).toEqual({ ok: false, kind: "rate_limited", retryAfterS: 17 });
  });

  it("maps 422, 5xx and network failures", async () => {
    expect(await exchangeJoinKey("http://localhost", "a", "b", async () => json(422, {}))).toEqual({ ok: false, kind: "rejected_request" });
    expect(await exchangeJoinKey("http://localhost", "a", "b", async () => json(503, {}))).toEqual({ ok: false, kind: "server_error" });
    const offline = await exchangeJoinKey("http://localhost", "a", "b", async () => {
      throw new TypeError("Failed to fetch");
    });
    expect(offline).toEqual({ ok: false, kind: "network" });
  });

  it("rejects a 200 without the expected members", async () => {
    expect(await exchangeJoinKey("http://localhost", "a", "b", async () => json(200, { token: "x" }))).toEqual({
      ok: false,
      kind: "bad_response",
    });
  });
});

describe("parseRetryAfter", () => {
  it("accepts seconds only, bounded", () => {
    expect(parseRetryAfter("30")).toBe(30);
    expect(parseRetryAfter("999999")).toBe(3600);
    expect(parseRetryAfter("0")).toBeUndefined();
    expect(parseRetryAfter("Wed, 21 Oct 2026 07:28:00 GMT")).toBeUndefined();
    expect(parseRetryAfter(null)).toBeUndefined();
  });
});
