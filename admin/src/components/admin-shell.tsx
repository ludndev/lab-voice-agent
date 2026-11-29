"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useRef } from "react";
import { useAuth } from "@/components/auth-provider";
import { LoginScreen } from "@/components/login-screen";
import { NAV_ITEMS, ariaCurrent } from "@/lib/nav";

/** Renders the login screen until a key is accepted; nothing sensitive before that. */
export function AdminGate({ children }: Readonly<{ children: React.ReactNode }>) {
  const { status } = useAuth();
  if (status === "loading") {
    return (
      <main className="flex min-h-screen items-center justify-center">
        <p role="status" className="text-muted">
          Chargement…
        </p>
      </main>
    );
  }
  if (status === "anonymous") return <LoginScreen />;
  return <Shell>{children}</Shell>;
}

function Shell({ children }: Readonly<{ children: React.ReactNode }>) {
  const pathname = usePathname();
  const { logout, focus, warning } = useAuth();
  const mainRef = useRef<HTMLElement>(null);
  useEffect(() => {
    if (focus === "main") mainRef.current?.focus(); // after a login, not after a restore
  }, [focus]);
  return (
    <div className="min-h-screen md:grid md:grid-cols-[14rem_1fr]">
      <a
        href="#contenu"
        className="sr-only focus:not-sr-only focus:absolute focus:left-2 focus:top-2 focus:z-10 focus:rounded-md focus:bg-background focus:px-3 focus:py-2"
      >
        Aller au contenu
      </a>
      <div className="border-b border-border md:border-b-0 md:border-r">
        <header className="flex items-center justify-between gap-3 px-4 py-3">
          <p className="font-semibold">Voice lab</p>
          <button
            type="button"
            onClick={logout}
            className="rounded-md border border-field px-3 py-1 text-sm"
          >
            Se déconnecter
          </button>
        </header>
        <nav aria-label="Administration" className="px-2 pb-2 md:pb-4">
          <ul className="flex flex-wrap gap-1 md:flex-col">
            {NAV_ITEMS.map((item) => {
              const current = ariaCurrent(pathname, item.href);
              return (
                <li key={item.href}>
                  <Link
                    href={item.href}
                    aria-current={current}
                    className={`block rounded-md px-3 py-2 text-sm ${
                      current ? "bg-surface font-semibold" : "text-muted hover:bg-surface"
                    }`}
                  >
                    {item.label}
                  </Link>
                </li>
              );
            })}
          </ul>
        </nav>
      </div>
      <main id="contenu" ref={mainRef} tabIndex={-1} className="min-w-0 px-4 py-6 md:px-8">
        {warning ? (
          <p role="status" className="mb-4 rounded-md border border-field px-3 py-2 text-sm">
            {warning}
          </p>
        ) : null}
        {children}
      </main>
    </div>
  );
}
