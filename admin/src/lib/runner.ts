/**
 * Framework-free cores of the request and unsaved-changes hooks (testable under Node without a
 * DOM or React renderer). `hooks.ts` wraps them.
 */

import type { ApiFailure, ApiResult } from "@/lib/request";

export type RequestState<T> =
  | { status: "idle" }
  | { status: "running" }
  | { status: "done"; data: T }
  | { status: "error"; error: ApiFailure };

export const IDLE: RequestState<never> = { status: "idle" };

export interface Runner<TBody, TData> {
  /** Runs `send` unless a request is pending (then returns undefined). */
  run: (body: TBody) => Promise<ApiResult<TData> | undefined>;
  /** Back to idle, unless a request is pending. */
  reset: () => void;
  /** (Re)enables state updates; call on mount. Safe to call again after `detach` (StrictMode). */
  attach: () => void;
  /** After this, an answer no longer updates the state (the request itself is not aborted). */
  detach: () => void;
  isPending: () => boolean;
  /** Replaces the function used by the next `run` (the latest closure of the component). */
  setSend: (send: (body: TBody) => Promise<ApiResult<TData>>) => void;
}

export function createRunner<TBody, TData>(
  send: (body: TBody) => Promise<ApiResult<TData>>,
  onState: (state: RequestState<TData>) => void,
): Runner<TBody, TData> {
  let pending = false;
  let attached = true;
  let current = send;
  return {
    setSend(next) {
      current = next;
    },
    async run(body) {
      if (pending) return undefined;
      pending = true;
      if (attached) onState({ status: "running" });
      try {
        const result = await current(body);
        if (attached) {
          onState(result.ok ? { status: "done", data: result.data } : { status: "error", error: result });
        }
        return result;
      } finally {
        pending = false;
      }
    },
    reset() {
      if (!pending && attached) onState(IDLE);
    },
    attach() {
      attached = true;
    },
    detach() {
      attached = false;
    },
    isPending: () => pending,
  };
}

interface UnloadTarget {
  addEventListener: (type: "beforeunload", listener: (event: Event) => void) => void;
  removeEventListener: (type: "beforeunload", listener: (event: Event) => void) => void;
}

/**
 * Installs the "leave this page?" prompt only while `dirty`. Returns the cleanup (a no-op when
 * nothing was installed).
 */
export function installUnloadGuard(target: UnloadTarget, dirty: boolean): () => void {
  if (!dirty) return () => undefined;
  const listener = (event: Event) => {
    event.preventDefault();
    (event as BeforeUnloadEvent).returnValue = ""; // legacy browsers need a value to prompt
  };
  target.addEventListener("beforeunload", listener);
  return () => target.removeEventListener("beforeunload", listener);
}
