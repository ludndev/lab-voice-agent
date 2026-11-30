import { describe, expect, it } from "vitest";
import {
  AGENT_FIELDS,
  AGENT_FOCUS_IDS,
  AGENT_SERVER_SPEC,
  type AgentForm,
  KNOWN_TOOLS,
  isAgentDirty,
  orderedTools,
  parseDuration,
  toAgentBody,
  toAgentForm,
  toggleTool,
  validateAgent,
} from "@/lib/agent-form";
import { mapIssues } from "@/lib/fields";

const PROFILE = {
  name: "Assistant",
  language: "fr" as const,
  system_prompt: "Tu es un assistant vocal.",
  greeting: "Bonjour.",
  max_duration_s: 600,
  tools: ["get_current_time", "end_call"] as ("end_call" | "get_current_time")[],
  updated_at: "2026-01-01T10:00:00Z",
};

function form(patch: Partial<AgentForm> = {}): AgentForm {
  return { ...toAgentForm(PROFILE), ...patch };
}

describe("agent form <-> API model", () => {
  it("converts a profile to a form with ordered tools and a text duration", () => {
    const converted = toAgentForm(PROFILE);
    expect(converted.max_duration_s).toBe("600");
    expect(converted.tools).toEqual(["end_call", "get_current_time"]);
  });

  it("builds a body without updated_at, trimmed, with an integer duration", () => {
    const body = toAgentBody(form({ name: "  Léa  ", max_duration_s: " 90 " }));
    expect(body).toEqual({
      name: "Léa",
      language: "fr",
      system_prompt: "Tu es un assistant vocal.",
      greeting: "Bonjour.",
      max_duration_s: 90,
      tools: ["end_call", "get_current_time"],
    });
    expect(body).not.toHaveProperty("updated_at");
  });

  it("refuses to build a body from an invalid form", () => {
    expect(toAgentBody(form({ name: "   " }))).toBeUndefined();
  });

  it("knows the tools of the schema enum", () => {
    expect([...KNOWN_TOOLS].sort()).toEqual(["end_call", "get_current_time"]);
    expect(orderedTools(["constructor", "end_call", "end_call", "__proto__"])).toEqual(["end_call"]);
  });

  it("toggles tools in a stable order", () => {
    expect(toggleTool([], "get_current_time", true)).toEqual(["get_current_time"]);
    expect(toggleTool(["get_current_time"], "end_call", true)).toEqual(["end_call", "get_current_time"]);
    expect(toggleTool(["end_call"], "end_call", false)).toEqual([]);
  });
});

describe("parseDuration", () => {
  it("accepts plain integers only", () => {
    expect(parseDuration("600")).toBe(600);
    expect(parseDuration(" 45 ")).toBe(45);
    for (const bad of ["", "1.5", "-3", "1e3", "abc", "0x10", "10 20", "1234567"]) {
      expect(parseDuration(bad)).toBeUndefined();
    }
  });
});

describe("validateAgent", () => {
  it("accepts the bounds", () => {
    expect(validateAgent(form({ max_duration_s: "30" })).size).toBe(0);
    expect(validateAgent(form({ max_duration_s: "3600" })).size).toBe(0);
    expect(validateAgent(form({ name: "x".repeat(100) })).size).toBe(0);
  });

  it("rejects out-of-range values with French messages", () => {
    const errors = validateAgent(
      form({
        name: "",
        system_prompt: "  ",
        greeting: "",
        max_duration_s: "29",
      }),
    );
    expect(errors.get("name")).toBe("Saisissez un nom.");
    expect(errors.get("system_prompt")).toContain("prompt système");
    expect(errors.get("greeting")).toContain("accueil");
    expect(errors.get("max_duration_s")).toContain("entre 30 et 3600");
    expect(validateAgent(form({ max_duration_s: "3601" })).has("max_duration_s")).toBe(true);
  });

  it("counts characters like the server (code points)", () => {
    // 100 emoji = 200 UTF-16 units but 100 characters: valid.
    expect(validateAgent(form({ name: "😀".repeat(100) })).has("name")).toBe(false);
    expect(validateAgent(form({ name: "😀".repeat(101) })).has("name")).toBe(true);
    expect(validateAgent(form({ system_prompt: "a".repeat(20001) })).has("system_prompt")).toBe(true);
    expect(validateAgent(form({ greeting: "a".repeat(1001) })).has("greeting")).toBe(true);
  });

  it("rejects an unknown language", () => {
    expect(validateAgent(form({ language: "de" as never })).has("language")).toBe(true);
  });
});

describe("dirty tracking", () => {
  it("is clean for the same values, whatever the tools order or the edge spaces", () => {
    const saved = form();
    expect(isAgentDirty(saved, form())).toBe(false);
    expect(isAgentDirty(saved, form({ name: " Assistant ", tools: ["get_current_time", "end_call"] }))).toBe(false);
  });

  it("is dirty after any change", () => {
    const saved = form();
    expect(isAgentDirty(saved, form({ name: "Autre" }))).toBe(true);
    expect(isAgentDirty(saved, form({ language: "en" }))).toBe(true);
    expect(isAgentDirty(saved, form({ system_prompt: "x" }))).toBe(true);
    expect(isAgentDirty(saved, form({ greeting: "x" }))).toBe(true);
    expect(isAgentDirty(saved, form({ max_duration_s: "601" }))).toBe(true);
    expect(isAgentDirty(saved, form({ tools: ["end_call"] }))).toBe(true);
  });
});

describe("server errors", () => {
  it("maps 422 field errors to inputs without echoing the server message", () => {
    const { errors, unmapped } = mapIssues(
      [
        { field: "name", type: "string_too_long" },
        { field: "max_duration_s", type: "greater_than_equal" },
        { field: "tools", type: "literal_error" },
      ],
      AGENT_SERVER_SPEC,
    );
    expect(unmapped).toBe(false);
    expect(errors.get("name")).toBe("Valeur trop longue.");
    expect(errors.get("max_duration_s")).toBe("Valeur trop petite.");
    expect(errors.get("tools")).toBe("Valeur non reconnue.");
  });

  it("only attaches allowlisted fields, with prototype names treated as unknown", () => {
    const { errors, unmapped } = mapIssues(
      [
        { field: "__proto__", type: "missing" },
        { field: "constructor", type: "missing" },
        { field: "toString", type: "missing" },
        { field: "hasOwnProperty", type: "missing" },
        { field: undefined, type: "missing" },
      ],
      AGENT_SERVER_SPEC,
    );
    expect(errors.size).toBe(0);
    expect(unmapped).toBe(true);
  });

  it("uses the field fallback for an unknown type, a generic text for a prototype-named type", () => {
    const { errors } = mapIssues(
      [
        { field: "name", type: "constructor" },
        { field: "greeting", type: "__proto__" },
      ],
      AGENT_SERVER_SPEC,
    );
    expect(errors.get("name")).toBe("Nom non valide.");
    expect(errors.get("greeting")).toBe("Message d'accueil non valide.");
  });

  it("keeps the first issue of a field", () => {
    const { errors } = mapIssues(
      [
        { field: "name", type: "string_too_short" },
        { field: "name", type: "string_too_long" },
      ],
      AGENT_SERVER_SPEC,
    );
    expect(errors.get("name")).toBe("Valeur trop courte.");
  });

  it("has a focus target for every field", () => {
    for (const field of AGENT_FIELDS) expect(AGENT_FOCUS_IDS.has(field)).toBe(true);
  });
});
