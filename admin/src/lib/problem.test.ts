import { describe, expect, it } from "vitest";
import {
  GENERIC_ERROR_MESSAGE,
  NETWORK_ERROR_MESSAGE,
  SERVER_ERROR_MESSAGE,
  parseProblem,
  problemMessage,
  thrownMessage,
} from "@/lib/problem";

describe("parseProblem", () => {
  it("keeps only string members", () => {
    expect(parseProblem({ code: "x", title: "T", detail: 3, extra: "y" })).toEqual({
      code: "x",
      title: "T",
    });
    expect(parseProblem(null)).toEqual({});
    expect(parseProblem("text")).toEqual({});
  });
});

describe("problemMessage", () => {
  it("maps known codes to a fixed French message", () => {
    expect(problemMessage(401, { code: "unauthorized", detail: "Missing or invalid bearer token." })).toBe(
      "Clé d'administration refusée.",
    );
    expect(problemMessage(422, { code: "validation_error" })).toContain("pas valides");
  });

  it("never displays the server title or detail", () => {
    const text = problemMessage(418, {
      code: "weird_thing",
      title: "<img src=x onerror=alert(1)>",
      detail: "secret detail",
    });
    expect(text).not.toContain("<");
    expect(text).not.toContain("secret detail");
    expect(text).toBe(`${GENERIC_ERROR_MESSAGE} (code : weird_thing)`);
  });

  it("does not echo a code that is not an identifier", () => {
    expect(problemMessage(400, { code: "<script>alert(1)</script>" })).toBe("Requête invalide.");
  });

  it("falls back on the status", () => {
    expect(problemMessage(503)).toBe(SERVER_ERROR_MESSAGE);
    expect(problemMessage(404, "not json")).toBe("Élément introuvable.");
    expect(problemMessage(undefined)).toBe(GENERIC_ERROR_MESSAGE);
  });

  it("always returns a string, even for names inherited from Object.prototype", () => {
    for (const code of ["__proto__", "constructor", "toString", "hasOwnProperty", "valueOf"]) {
      for (const status of [401, 418, 500, undefined]) {
        expect(typeof problemMessage(status, { code })).toBe("string");
      }
    }
    for (const code of [42, null, { a: 1 }, ["unauthorized"], true]) {
      expect(typeof problemMessage(400, { code })).toBe("string");
    }
    expect(problemMessage(401, JSON.parse('{"code":"__proto__"}'))).toBe("Clé d'administration refusée.");
    expect(problemMessage(418, JSON.parse('{"code":"__proto__"}'))).toBe(GENERIC_ERROR_MESSAGE);
    expect(problemMessage(400, JSON.parse('{"__proto__":{"code":"x"}}'))).toBe("Requête invalide.");
  });

  it("has a distinct network message", () => {
    expect(thrownMessage()).toBe(NETWORK_ERROR_MESSAGE);
    expect(NETWORK_ERROR_MESSAGE).not.toBe(problemMessage(401));
  });
});
