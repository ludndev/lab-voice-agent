"use client";

import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/form";
import type { ResourceState } from "@/lib/hooks";

export type Tone = "ok" | "ko" | "neutral" | "warn";

const TONE_CLASS = new Map<Tone, string>([
  ["ok", "border-success text-success"],
  ["ko", "border-danger text-danger"],
  ["warn", "border-warning text-warning"],
  ["neutral", "border-field text-foreground"],
]);

const TONE_MARK = new Map<Tone, string>([
  ["ok", "✓"],
  ["ko", "✕"],
  ["warn", "!"],
  ["neutral", "•"],
]);

/** State badge: always text (the mark and the colour only reinforce it). */
export function Badge({ tone, children }: Readonly<{ tone: Tone; children: React.ReactNode }>) {
  return (
    <span
      className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-sm font-medium ${TONE_CLASS.get(tone) ?? ""}`}
    >
      <span aria-hidden="true">{TONE_MARK.get(tone)}</span>
      {children}
    </span>
  );
}

/**
 * Live regions for the outcome of an action. Both containers stay in the page (an announcement
 * is more reliable when the region exists before its text changes): `status` is polite,
 * `alert` is assertive.
 */
export function ActionStatus({
  status,
  alert,
}: Readonly<{ status?: string; alert?: string }>) {
  return (
    <div className="min-h-6">
      <p role="status" className="text-sm font-medium text-success">
        {status}
      </p>
      <p role="alert" className="text-sm font-medium text-danger">
        {alert}
      </p>
    </div>
  );
}

/** Prominent notice (for example a provider `warning`). */
export function Notice({
  tone,
  role,
  children,
}: Readonly<{ tone: "warn" | "info"; role?: "alert" | "status"; children: React.ReactNode }>) {
  const look = tone === "warn" ? "border-warning" : "border-field";
  return (
    <div role={role} className={`rounded-md border-2 bg-surface px-3 py-2 text-sm [overflow-wrap:anywhere] ${look}`}>
      {children}
    </div>
  );
}

/** Loading, error (with retry) and ready states of a `useResource`. */
export function ResourceView<T>({
  state,
  reload,
  what,
  children,
}: Readonly<{
  state: ResourceState<T>;
  reload: () => void;
  what: string;
  children: (data: T) => React.ReactNode;
}>) {
  if (state.status === "loading") {
    return (
      <p role="status" className="text-muted">
        Chargement de {what}…
      </p>
    );
  }
  if (state.status === "error") {
    if (state.error.aborted) return null;
    return (
      <div className="space-y-3">
        <p role="alert" className="font-medium text-danger">
          Impossible de charger {what}. {state.error.message}
        </p>
        <Button onClick={reload}>Réessayer</Button>
      </div>
    );
  }
  return <>{children(state.data)}</>;
}

/** Copy to the clipboard with a polite confirmation. Only used for public, non-secret values. */
export function CopyButton({ value, what }: Readonly<{ value: string; what: string }>) {
  const [message, setMessage] = useState("");
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);

  const copy = async () => {
    let next: string;
    try {
      await navigator.clipboard.writeText(value);
      next = `${what} copié.`;
    } catch {
      next = "Copie impossible : sélectionnez le texte et copiez-le.";
    }
    setMessage(next);
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setMessage(""), 4000);
  };

  return (
    <span className="inline-flex flex-wrap items-center gap-2">
      <Button onClick={() => void copy()}>
        Copier<span className="sr-only"> : {what}</span>
      </Button>
      <span role="status" className="text-sm text-muted">
        {message}
      </span>
    </span>
  );
}
