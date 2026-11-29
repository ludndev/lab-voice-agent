"use client";

import { useEffect, useRef, useState } from "react";
import { useAuth } from "@/components/auth-provider";

export function LoginScreen() {
  const { login, notice, focus } = useAuth();
  const [error, setError] = useState<string | undefined>();
  const [pending, setPending] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const submitting = useRef(false);
  useEffect(() => {
    if (focus === "key") inputRef.current?.focus(); // after a logout
  }, [focus]);

  async function onSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting.current) return; // a second quick submit must not send a second request
    submitting.current = true;
    const form = event.currentTarget;
    const value = new FormData(form).get("admin-key");
    setPending(true);
    setError(undefined);
    try {
      const result = await login(typeof value === "string" ? value : "");
      if (!result.ok) {
        setError(result.message);
        form.reset(); // never keep a refused key in the field
        inputRef.current?.focus();
      }
    } finally {
      submitting.current = false;
      setPending(false);
    }
  }

  const message = error ?? notice;

  return (
    <main className="mx-auto flex min-h-screen max-w-md flex-col justify-center px-4 py-10">
      <h1 className="text-2xl font-semibold">Administration</h1>
      <p className="mt-2 text-muted">Saisissez la clé d&apos;administration de l&apos;API.</p>
      <form onSubmit={onSubmit} className="mt-6 space-y-4" noValidate>
        <div>
          <label htmlFor="admin-key" className="block text-sm font-medium">
            Clé d&apos;administration
          </label>
          <input
            id="admin-key"
            ref={inputRef}
            name="admin-key"
            type="password"
            autoComplete="off"
            autoCapitalize="none"
            spellCheck={false}
            required
            aria-describedby="admin-key-error"
            aria-invalid={error ? true : undefined}
            className="mt-1 block w-full rounded-md border border-field bg-background px-3 py-2"
          />
        </div>
        <div id="admin-key-error" role="alert" className="min-h-6 text-sm text-danger">
          {message}
        </div>
        <button
          type="submit"
          disabled={pending}
          className="rounded-md bg-accent px-4 py-2 font-medium text-on-accent disabled:opacity-60"
        >
          {pending ? "Vérification…" : "Se connecter"}
        </button>
      </form>
    </main>
  );
}
