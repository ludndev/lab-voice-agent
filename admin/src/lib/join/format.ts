/** Call length in French: "45 s", "2 min 05 s". */
export function formatDuration(totalSeconds: number): string {
  const s = Math.max(0, Math.floor(totalSeconds));
  if (s < 60) return `${s} s`;
  const minutes = Math.floor(s / 60);
  const seconds = String(s % 60).padStart(2, "0");
  return `${minutes} min ${seconds} s`;
}

/** The short status line shown under the title for each phase (null when the phase has none). */
export function statusLine(phase: string, agentPresent: boolean, reconnecting: boolean): string | null {
  switch (phase) {
    case "requesting-mic":
      return "Autorisez l'accès au microphone dans la fenêtre du navigateur…";
    case "exchanging":
      return "Vérification du lien…";
    case "connecting":
      return "Connexion à l'appel…";
    case "connected":
      if (reconnecting) return "Connexion instable, reconnexion en cours…";
      return agentPresent ? "Connecté. L'assistant est en ligne." : "Connecté. En attente de l'assistant…";
    default:
      return null;
  }
}
