import { Suspense } from "react";
import { CallDetailPlaceholder } from "@/components/call-detail-placeholder";

export default function CallDetailPage() {
  // useSearchParams needs a Suspense boundary in a static export (the query is read client-side).
  return (
    <Suspense fallback={<p className="text-muted">Chargement…</p>}>
      <CallDetailPlaceholder />
    </Suspense>
  );
}
