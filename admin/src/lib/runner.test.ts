import { describe, expect, it } from "vitest";
import { valuesAfterSave } from "@/lib/fields";
import { type AgentForm, isAgentDirty } from "@/lib/agent-form";
import { type ProviderTestResult, isStoredTest, toProviderBody, validateProvider } from "@/lib/provider-form";
import type { ApiResult } from "@/lib/request";
import { type RequestState, createRunner, installUnloadGuard } from "@/lib/runner";

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}

describe("createRunner (useRequest core)", () => {
  it("ignores a second run while one is pending and sends once", async () => {
    const gate = deferred<ApiResult<string>>();
    let calls = 0;
    const states: RequestState<string>[] = [];
    const runner = createRunner<number, string>(() => {
      calls += 1;
      return gate.promise;
    }, (s) => states.push(s));
    const first = runner.run(1);
    expect(runner.isPending()).toBe(true);
    expect(await runner.run(2)).toBeUndefined();
    gate.resolve({ ok: true, data: "x" });
    expect(await first).toEqual({ ok: true, data: "x" });
    expect(calls).toBe(1);
    expect(runner.isPending()).toBe(false);
    expect(states.map((s) => s.status)).toEqual(["running", "done"]);
  });

  it("accepts a new run once the previous one settled, and reports failures", async () => {
    const states: RequestState<string>[] = [];
    const failure = { ok: false as const, status: 409, message: "m", issues: [], aborted: false };
    const runner = createRunner<undefined, string>(() => Promise.resolve(failure), (s) => states.push(s));
    await runner.run(undefined);
    await runner.run(undefined);
    expect(states.map((s) => s.status)).toEqual(["running", "error", "running", "error"]);
  });

  it("does not reset while pending, and resets when idle", async () => {
    const gate = deferred<ApiResult<string>>();
    const states: RequestState<string>[] = [];
    const runner = createRunner<undefined, string>(() => gate.promise, (s) => states.push(s));
    const pending = runner.run(undefined);
    runner.reset();
    expect(states.map((s) => s.status)).toEqual(["running"]);
    gate.resolve({ ok: true, data: "x" });
    await pending;
    runner.reset();
    expect(states.at(-1)?.status).toBe("idle");
  });

  it("drops the answer after detach but still returns it, and survives detach then attach", async () => {
    const gate = deferred<ApiResult<string>>();
    const states: RequestState<string>[] = [];
    const runner = createRunner<undefined, string>(() => gate.promise, (s) => states.push(s));
    const pending = runner.run(undefined);
    runner.detach();
    gate.resolve({ ok: true, data: "late" });
    expect(await pending).toEqual({ ok: true, data: "late" });
    expect(states.map((s) => s.status)).toEqual(["running"]);
    runner.attach();
    await runner.run(undefined);
    expect(states.at(-1)?.status).toBe("done"); // updates flow again after attach
  });
});

describe("installUnloadGuard (useUnsavedGuard core)", () => {
  it("installs nothing while clean", () => {
    const target = new EventTarget();
    const cleanup = installUnloadGuard(target, false);
    const event = new Event("beforeunload", { cancelable: true });
    target.dispatchEvent(event);
    expect(event.defaultPrevented).toBe(false);
    cleanup();
  });

  it("prompts while dirty and stops after cleanup", () => {
    const target = new EventTarget();
    const cleanup = installUnloadGuard(target, true);
    const dirtyEvent = new Event("beforeunload", { cancelable: true });
    target.dispatchEvent(dirtyEvent);
    expect(dirtyEvent.defaultPrevented).toBe(true);
    cleanup();
    const cleanEvent = new Event("beforeunload", { cancelable: true });
    target.dispatchEvent(cleanEvent);
    expect(cleanEvent.defaultPrevented).toBe(false);
  });
});

describe("valuesAfterSave (edits typed while a save is in flight)", () => {
  const snapshot = { name: "A1", tools: ["end_call"] as string[] };
  const next = { name: "A1", tools: ["end_call"] as string[] };

  it("takes the server values when nothing was typed since the submit", () => {
    expect(valuesAfterSave(snapshot, { name: "A1", tools: ["end_call"] }, { name: "A1!", tools: [] })).toEqual({
      name: "A1!",
      tools: [],
    });
  });

  it("keeps what the user typed meanwhile, so the form stays dirty", () => {
    const current = { name: "A12", tools: ["end_call"] };
    expect(valuesAfterSave(snapshot, current, next)).toBe(current);
    const toggled = { name: "A1", tools: [] as string[] };
    expect(valuesAfterSave(snapshot, toggled, next)).toBe(toggled);
  });

  it("leaves the agent form dirty after such a save", () => {
    const form = (name: string): AgentForm => ({
      name,
      language: "fr",
      system_prompt: "p",
      greeting: "g",
      max_duration_s: "60",
      tools: [],
    });
    const submitted = form("A1");
    const typed = form("A12");
    const shown = valuesAfterSave(submitted, typed, form("A1"));
    expect(isAgentDirty(form("A1"), shown)).toBe(true);
  });
});

describe("dirty durations and legacy voice", () => {
  it("compares the duration as a number", () => {
    const base: AgentForm = { name: "n", language: "fr", system_prompt: "p", greeting: "g", max_duration_s: "600", tools: [] };
    expect(isAgentDirty(base, { ...base, max_duration_s: "0600" })).toBe(false);
    expect(isAgentDirty(base, { ...base, max_duration_s: " 600 " })).toBe(false);
    expect(isAgentDirty(base, { ...base, max_duration_s: "601" })).toBe(true);
    expect(isAgentDirty(base, { ...base, max_duration_s: "abc" })).toBe(true);
  });

  it("neither validates nor sends a hidden legacy voice for llm and stt", () => {
    const form = { preset: "custom" as const, base_url: "http://h/v1", model: "m", voice: "legacy\u0000" };
    for (const kind of ["llm", "stt"] as const) {
      expect(validateProvider(kind, form).size).toBe(0);
      expect(toProviderBody(kind, form)?.voice).toBeNull();
    }
    expect(validateProvider("tts", form).has("voice")).toBe(true);
  });
});

describe("isStoredTest", () => {
  it("recognises the API note for a result that was not stored", () => {
    const stored: ProviderTestResult = { ok: true, detail: "api key present" };
    const notStored: ProviderTestResult = { ok: true, detail: "configuration changed during the test, result not stored" };
    expect(isStoredTest(stored)).toBe(true);
    expect(isStoredTest({ ok: true })).toBe(true);
    expect(isStoredTest(notStored)).toBe(false);
  });
});
