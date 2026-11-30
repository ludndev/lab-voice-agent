import { describe, expect, it } from "vitest";
import { channelLabel, channelState } from "@/lib/channels";
import { charCount, formatDateTime, formatDuration, formatMs, retentionText, safeText } from "@/lib/format";
import { failure, parseIssues } from "@/lib/request";

describe("parseIssues", () => {
  it("keeps the body field of each error and the type, nothing else", () => {
    const issues = parseIssues({
      errors: [
        { loc: ["body", "name"], msg: "server text <script>", type: "string_too_short" },
        { loc: ["body", "tools", 0], msg: "x", type: "literal_error" },
        { loc: ["query", "limit"], msg: "x", type: "int_parsing" },
        { loc: [], msg: "x", type: 5 },
        "not an object",
        null,
      ],
    });
    expect(issues).toEqual([
      { field: "name", type: "string_too_short" },
      { field: "tools", type: "literal_error" },
      { field: undefined, type: "int_parsing" },
      { field: undefined, type: "" },
    ]);
    expect(JSON.stringify(issues)).not.toContain("script");
  });

  it("tolerates anything that is not a problem body", () => {
    for (const body of [undefined, null, 3, "x", [], {}, { errors: "no" }]) {
      expect(parseIssues(body)).toEqual([]);
    }
  });

  it("caps the number of issues", () => {
    const errors = Array.from({ length: 500 }, () => ({ loc: ["body", "name"], type: "missing" }));
    expect(parseIssues({ errors }).length).toBe(50);
  });
});

describe("failure", () => {
  it("uses the fixed French table, never the server text", () => {
    const result = failure(422, {
      code: "validation_error",
      detail: "<img src=x onerror=alert(1)>",
      errors: [{ loc: ["body", "name"], type: "missing" }],
    });
    expect(result.message).toBe("Les données envoyées ne sont pas valides.");
    expect(result.issues).toEqual([{ field: "name", type: "missing" }]);
    expect(result.status).toBe(422);
  });

  it("keeps issues for 422 only", () => {
    expect(failure(500, { errors: [{ loc: ["body", "name"], type: "x" }] }).issues).toEqual([]);
  });

  it("maps the test conflict and survives prototype-named codes", () => {
    expect(failure(409, { code: "conflict" }).message).toContain("conflit");
    expect(failure(500, { code: "__proto__" }).message).toContain("erreur");
    expect(failure(404, { code: "constructor" }).message).toBe("Élément introuvable. (code : constructor)");
  });
});

describe("channels", () => {
  it("names channels from a Map and passes unknown names through as text", () => {
    expect(channelLabel("slack")).toBe("Slack");
    expect(channelLabel("__proto__")).toBe("__proto__");
    expect(channelLabel("constructor")).toBe("constructor");
    expect(channelLabel("x".repeat(100)).length).toBe(40);
  });

  it("states connected, disconnected and unknown in words", () => {
    expect(channelState(true).label).toBe("Connecté");
    expect(channelState(false).label).toBe("Déconnecté");
    expect(channelState(null)).toEqual({ tone: "neutral", label: "Non configuré ou inconnu" });
  });
});

describe("format", () => {
  it("formats durations", () => {
    expect(formatDuration(600)).toBe("10 min");
    expect(formatDuration(90)).toBe("1 min 30 s");
    expect(formatDuration(45)).toBe("45 s");
    expect(formatDuration(-1)).toBe("");
    expect(formatDuration(Number.NaN)).toBe("");
  });

  it("formats milliseconds and dates defensively", () => {
    expect(formatMs(420.4)).toBe("420 ms");
    expect(formatMs(null)).toBeUndefined();
    expect(formatMs(Number.NaN)).toBeUndefined();
    expect(formatDateTime("not a date")).toBeUndefined();
    expect(formatDateTime(null)).toBeUndefined();
    expect(formatDateTime("2026-01-01T10:00:00Z")).toMatch(/2026/);
  });

  it("explains retention 0 as keep forever", () => {
    expect(retentionText(0)).toContain("sans limite");
    expect(retentionText(1)).toBe("1 jour");
    expect(retentionText(30)).toBe("30 jours");
  });

  it("cleans server text", () => {
    expect(safeText("a\u0000b c\n")).toBe("a b c");
    expect(safeText("x".repeat(500), 10)).toHaveLength(10);
    expect(safeText(null)).toBe("");
  });

  it("counts code points", () => {
    expect(charCount("😀a")).toBe(2);
  });
});
