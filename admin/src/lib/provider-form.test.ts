import { describe, expect, it } from "vitest";
import { mapIssues, firstInvalid, withoutError } from "@/lib/fields";
import {
  FIRST_BYTE_LABELS,
  KEY_ENV_VARS,
  PRESET_INFO,
  PROVIDER_KINDS,
  PROVIDER_SERVER_SPEC,
  type ProviderForm,
  type ProviderOut,
  isProviderDirty,
  testFailureMessage,
  toProviderBody,
  toProviderForm,
  validateBaseUrl,
  validateProvider,
} from "@/lib/provider-form";

const OUT: ProviderOut = {
  kind: "tts",
  preset: "local",
  base_url: "http://speaches:8000/v1",
  model: null,
  voice: "ff_siwis",
  key_present: false,
  effective: { base_url: "http://speaches:8000/v1", model: "kokoro", voice: "ff_siwis" },
  last_test: null,
  updated_at: null,
};

function form(patch: Partial<ProviderForm> = {}): ProviderForm {
  return { ...toProviderForm(OUT), ...patch };
}

describe("validateBaseUrl", () => {
  it("accepts empty, http and https", () => {
    for (const ok of ["", "  ", "http://ollama:11434/v1", "https://openrouter.ai/api/v1", "HTTP://Host/v1"]) {
      expect(validateBaseUrl(ok)).toBeUndefined();
    }
  });

  it("rejects other schemes, credentials, query, fragment and malformed URLs", () => {
    const bad = [
      "ftp://host/v1",
      "file:///etc/passwd",
      "javascript:alert(1)",
      "//host/v1",
      "host/v1",
      "https://",
      "https://user:pass@host/v1",
      "https://user@host/v1",
      "https://host/v1?x=1",
      "https://host/v1#frag",
      "https://ho st/v1",
      "http:example.com",
      "https://host/​v1",
      "https://host/v\n1",
    ];
    for (const value of bad) expect(validateBaseUrl(value), value).toBeTypeOf("string");
  });

  it("mentions credentials in a specific message", () => {
    expect(validateBaseUrl("https://u:p@h/v1")).toContain("identifiants");
  });

  it("caps the length at 500 characters", () => {
    expect(validateBaseUrl(`https://h/${"a".repeat(600)}`)).toContain("500");
  });
});

describe("validateProvider", () => {
  it("accepts a valid TTS form", () => {
    expect(validateProvider("tts", form()).size).toBe(0);
  });

  it("refuses a voice for llm and stt, mirroring the server", () => {
    expect(validateProvider("llm", form({ voice: "x" })).get("voice")).toContain("TTS");
    expect(validateProvider("stt", form({ voice: "x" })).has("voice")).toBe(true);
    expect(validateProvider("llm", form({ voice: "" })).size).toBe(0);
  });

  it("checks lengths and invisible characters of model and voice", () => {
    expect(validateProvider("llm", form({ voice: "", model: "m".repeat(201) })).has("model")).toBe(true);
    expect(validateProvider("tts", form({ voice: "v".repeat(101) })).has("voice")).toBe(true);
    expect(validateProvider("llm", form({ voice: "", model: "gpt‮" })).has("model")).toBe(true);
    expect(validateProvider("tts", form({ voice: "a\u0000b" })).has("voice")).toBe(true);
  });

  it("rejects a preset outside the list", () => {
    expect(validateProvider("llm", form({ voice: "", preset: "hax" as never })).has("preset")).toBe(true);
  });
});

describe("form <-> API body", () => {
  it("maps stored values (not effective ones) into the form", () => {
    expect(toProviderForm(OUT)).toEqual({
      preset: "local",
      base_url: "http://speaches:8000/v1",
      model: "",
      voice: "ff_siwis",
    });
  });

  it("turns blanks into null and never carries an API key field", () => {
    const body = toProviderBody("tts", form({ base_url: "  ", model: "  kokoro  " }));
    expect(body).toEqual({ preset: "local", base_url: null, model: "kokoro", voice: "ff_siwis" });
    expect(Object.keys(body ?? {}).sort()).toEqual(["base_url", "model", "preset", "voice"]);
  });

  it("never sends a voice for llm and stt", () => {
    expect(toProviderBody("llm", form({ voice: "" }))?.voice).toBeNull();
  });

  it("returns undefined for an invalid form", () => {
    expect(toProviderBody("llm", form({ voice: "", base_url: "ftp://x" }))).toBeUndefined();
  });
});

describe("dirty tracking", () => {
  it("ignores edge spaces and the voice of non-TTS providers", () => {
    expect(isProviderDirty("tts", form(), form({ model: "  " }))).toBe(false);
    expect(isProviderDirty("llm", form(), form({ voice: "other" }))).toBe(false);
  });

  it("detects changes", () => {
    expect(isProviderDirty("tts", form(), form({ preset: "custom" }))).toBe(true);
    expect(isProviderDirty("tts", form(), form({ base_url: "http://x" }))).toBe(true);
    expect(isProviderDirty("tts", form(), form({ voice: "af_heart" }))).toBe(true);
    expect(isProviderDirty("tts", form(), form({ model: "m" }))).toBe(true);
  });
});

describe("lookup tables are Maps", () => {
  it("covers every kind and preset", () => {
    for (const kind of PROVIDER_KINDS) expect(KEY_ENV_VARS.get(kind)).toBe(`${kind.toUpperCase()}_API_KEY`);
    for (const preset of ["cloud-start", "local", "mixed", "custom"] as const) {
      expect(PRESET_INFO.get(preset)?.help.length).toBeGreaterThan(20);
    }
    expect(FIRST_BYTE_LABELS.get("stt")).toBeUndefined();
  });

  it("does not resolve inherited property names", () => {
    for (const name of ["__proto__", "constructor", "toString", "hasOwnProperty"]) {
      expect(KEY_ENV_VARS.get(name)).toBeUndefined();
      expect(FIRST_BYTE_LABELS.get(name)).toBeUndefined();
      expect(PRESET_INFO.get(name as never)).toBeUndefined();
    }
  });

  it("documents local defaults without hard-coded URLs", () => {
    expect(PRESET_INFO.get("local")?.help).not.toMatch(/https?:\/\//);
  });
});

describe("server errors", () => {
  it("maps base_url value errors to the French rule and ignores unknown fields", () => {
    const { errors, unmapped } = mapIssues(
      [
        { field: "base_url", type: "value_error" },
        { field: "api_key", type: "extra_forbidden" },
      ],
      PROVIDER_SERVER_SPEC,
    );
    expect(errors.get("base_url")).toContain("http://");
    expect(errors.has("api_key")).toBe(false);
    expect(unmapped).toBe(true);
  });

  it("maps voice errors for non-TTS kinds", () => {
    const { errors } = mapIssues([{ field: "voice", type: "value_error" }], PROVIDER_SERVER_SPEC);
    expect(errors.get("voice")).toContain("TTS");
  });

  it("finds the first invalid field in form order", () => {
    const errors = new Map([
      ["model", "x"],
      ["base_url", "y"],
    ]);
    expect(firstInvalid(["preset", "base_url", "model", "voice"], errors)).toBe("base_url");
    expect(firstInvalid(["preset"], errors)).toBeUndefined();
    expect(withoutError(errors, "model").has("model")).toBe(false);
    expect(errors.has("model")).toBe(true);
  });
});

describe("test failures", () => {
  it("explains a 409 in French", () => {
    expect(testFailureMessage(409, "x")).toContain("déjà en cours");
    expect(testFailureMessage(500, "boom")).toBe("boom");
  });
});
