import Link from "next/link";

export default function Home() {
  return (
    <main className="mx-auto max-w-2xl px-4 py-12">
      <h1 className="text-2xl font-semibold">Voice lab</h1>
      <p className="mt-3 text-muted">Laboratoire vocal : agent, fournisseurs et appels.</p>
      <p className="mt-6">
        <Link className="text-accent underline underline-offset-4" href="/admin/">
          Ouvrir l&apos;administration
        </Link>
      </p>
    </main>
  );
}
