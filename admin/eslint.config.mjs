import { defineConfig, globalIgnores } from "eslint/config";
import nextVitals from "eslint-config-next/core-web-vitals";
import nextTs from "eslint-config-next/typescript";

export default defineConfig([
  ...nextVitals,
  ...nextTs,
  {
    rules: {
      // The key is a secret: never persist it in localStorage (sessionStorage only, src/lib/api.ts).
      "no-restricted-globals": [
        "error",
        { name: "localStorage", message: "Use sessionStorage via src/lib/api.ts (no persistent secret)." },
      ],
      "no-restricted-properties": [
        "error",
        { object: "window", property: "localStorage", message: "Use sessionStorage via src/lib/api.ts." },
        { object: "globalThis", property: "localStorage", message: "Use sessionStorage via src/lib/api.ts." },
        { object: "self", property: "localStorage", message: "Use sessionStorage via src/lib/api.ts." },
      ],
    },
  },
  globalIgnores([".next/**", "out/**", "build/**", "next-env.d.ts", "src/api/schema.d.ts"]),
]);
