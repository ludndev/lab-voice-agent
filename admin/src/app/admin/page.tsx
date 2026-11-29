import Link from "next/link";

export default function AdminDashboard() {
  return (
    <main className="mx-auto max-w-4xl px-4 py-10">
      <h1 className="text-2xl font-semibold">Administration</h1>
      <p className="mt-3 text-muted">
        Tableau de bord provisoire. L&apos;authentification (T-050) et les pages d&apos;appels et de
        configuration (T-051, T-052) arrivent dans les prochains tickets.
      </p>
      <p className="mt-6">
        <Link className="text-accent underline underline-offset-4" href="/">
          Retour à l&apos;accueil
        </Link>
      </p>
    </main>
  );
}
