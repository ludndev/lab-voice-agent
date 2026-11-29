import { fileURLToPath } from "node:url";
import { ESLint } from "eslint";
import { describe, expect, it } from "vitest";

const eslint = new ESLint({
  cwd: fileURLToPath(new URL("../..", import.meta.url)),
});

async function messages(code: string) {
  const [result] = await eslint.lintText(code, { filePath: "src/lib/fixture.ts" });
  return result?.messages.map((m) => m.ruleId) ?? [];
}

describe("localStorage is forbidden by ESLint", () => {
  it.each([
    ["bare global", "export const a = localStorage.getItem('k');"],
    ["window.localStorage", "export const a = window.localStorage.getItem('k');"],
    ["globalThis.localStorage", "export const a = globalThis.localStorage.getItem('k');"],
    ["self.localStorage", "export const a = self.localStorage.getItem('k');"],
    ["window['localStorage']", "export const a = window['localStorage'].getItem('k');"],
  ])("rejects %s", async (_name, code) => {
    const rules = await messages(code);
    expect(
      rules.some((rule) => rule === "no-restricted-globals" || rule === "no-restricted-properties"),
    ).toBe(true);
  });

  it("accepts sessionStorage", async () => {
    expect(await messages("export const a = sessionStorage.getItem('k');")).toEqual([]);
  });
});
