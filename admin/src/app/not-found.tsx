import Link from "next/link";

export default function NotFound() {
  return (
    <main className="mx-auto max-w-2xl px-4 py-12">
      <h1 className="text-2xl font-semibold">Page introuvable</h1>
      <p className="mt-3 text-muted">Cette adresse ne correspond à aucune page.</p>
      <p className="mt-6">
        <Link className="text-accent underline underline-offset-4" href="/admin/">
          Aller à l&apos;administration
        </Link>
      </p>
    </main>
  );
}
