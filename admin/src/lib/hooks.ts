/**
 * Small client hooks for the admin pages (no data library): `useResource` reads, `usePut`
 * sends, `useUnsavedGuard` protects unsaved edits. All requests go through the typed client
 * (`getApiClient`), so the Bearer middleware and the 401 -> logout behaviour of the auth
 * controller apply unchanged.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import type { ApiFailure, ApiResult } from "@/lib/request";

export type ResourceState<T> =
  | { status: "loading" }
  | { status: "error"; error: ApiFailure }
  | { status: "ready"; data: T };

/**
 * Loads a resource once on mount (and again on `reload`). The request is aborted on unmount, and
 * a result that arrives after the effect was cleaned up is dropped, so React StrictMode (which
 * runs effect, cleanup, effect) neither shows stale data nor warns. `load` must be stable
 * (a module-level function or a `useCallback`).
 */
export function useResource<T>(
  load: (signal: AbortSignal) => Promise<ApiResult<T>>,
): { state: ResourceState<T>; reload: () => void } {
  const [state, setState] = useState<ResourceState<T>>({ status: "loading" });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal).then((result) => {
      if (controller.signal.aborted) return;
      if (result.ok) setState({ status: "ready", data: result.data });
      else setState({ status: "error", error: result });
    });
    return () => controller.abort();
    // `attempt` re-runs the request on `reload`.
  }, [load, attempt]);

  const reload = useCallback(() => {
    setState({ status: "loading" });
    setAttempt((n) => n + 1);
  }, []);

  return { state, reload };
}

export type RequestState<T> =
  | { status: "idle" }
  | { status: "running" }
  | { status: "done"; data: T }
  | { status: "error"; error: ApiFailure };

const IDLE = { status: "idle" } as const;

/**
 * Runs one request at a time (a second `run` while one is pending is ignored) and keeps its
 * state. Used for PUT (save) and for the provider test (POST). An answer arriving after the
 * component unmounted is ignored; the request itself is not aborted, because a PUT already
 * sent is applied by the server either way.
 */
export function useRequest<TBody, TData>(
  send: (body: TBody) => Promise<ApiResult<TData>>,
): {
  state: RequestState<TData>;
  run: (body: TBody) => Promise<ApiResult<TData> | undefined>;
  reset: () => void;
} {
  const [state, setState] = useState<RequestState<TData>>(IDLE);
  const pending = useRef(false);
  const mounted = useRef(false);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const run = useCallback(
    async (body: TBody) => {
      if (pending.current) return undefined;
      pending.current = true;
      setState({ status: "running" });
      try {
        const result = await send(body);
        if (mounted.current) {
          setState(result.ok ? { status: "done", data: result.data } : { status: "error", error: result });
        }
        return result;
      } finally {
        pending.current = false;
      }
    },
    [send],
  );

  const reset = useCallback(() => {
    if (!pending.current) setState(IDLE);
  }, []);

  return { state, run, reset };
}

/** `usePut`: a save is a request that sends a body and keeps the outcome. */
export const usePut = useRequest;

/** Asks the browser to confirm leaving the page, only while `dirty` is true. */
export function useUnsavedGuard(dirty: boolean): void {
  useEffect(() => {
    if (!dirty) return undefined;
    const onBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = ""; // legacy browsers need a value to show the prompt
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [dirty]);
}

/** Moves focus to the element with `id` when `request` changes (a counter bumped on submit errors). */
export function useFocusOn(request: { id: string; n: number } | undefined): void {
  useEffect(() => {
    if (request) document.getElementById(request.id)?.focus();
  }, [request]);
}
