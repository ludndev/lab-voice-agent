"use client";

import { useSearchParams } from "next/navigation";
import { Placeholder } from "@/components/placeholder";

export function CallDetailPlaceholder() {
  const id = useSearchParams().get("id");
  return (
    <Placeholder title="Détail de l'appel" ticket="T-051">
      {id ? (
        <p className="mt-3">
          Appel : <code className="break-all">{id}</code>
        </p>
      ) : (
        <p className="mt-3" role="alert">
          Identifiant manquant
        </p>
      )}
    </Placeholder>
  );
}
