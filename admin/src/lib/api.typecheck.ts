/**
 * Compile-time check (`pnpm typecheck`): the generated schema and the client agree with the
 * real operations of `openapi.json`. Nothing here runs; if the API contract changes in an
 * incompatible way, `tsc` fails and `pnpm gen:api` plus a fix is needed.
 */

import type { ApiClient } from "@/lib/api";

export async function typecheckOperations(client: ApiClient): Promise<number> {
  // getStatus: GET /v1/status
  const status = await client.GET("/v1/status");
  const uptime: number | undefined = status.data?.api.uptime_s;
  const databaseOk: boolean | undefined = status.data?.api.database_ok;

  // listProviders: GET /v1/providers
  const providers = await client.GET("/v1/providers");
  const keyPresent: boolean | undefined = providers.data?.providers[0]?.key_present;

  // getProvider: path parameter `kind` is typed from the schema.
  await client.GET("/v1/providers/{kind}", { params: { path: { kind: "llm" } } });

  // @ts-expect-error: a path that is not in the OpenAPI document does not compile.
  await client.GET("/v1/does-not-exist");

  // @ts-expect-error: `kind` only accepts the provider kinds of the schema.
  await client.GET("/v1/providers/{kind}", { params: { path: { kind: "nope" } } });

  return [uptime, databaseOk, keyPresent].length;
}
