export function Placeholder({
  title,
  ticket,
  children,
}: Readonly<{ title: string; ticket: string; children?: React.ReactNode }>) {
  return (
    <>
      <h1 className="text-2xl font-semibold">{title}</h1>
      <p className="mt-3 text-muted">Cette page sera complétée par le ticket {ticket}.</p>
      {children}
    </>
  );
}
