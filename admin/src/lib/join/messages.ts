/**
 * French messages of the join page. Every failure maps to a fixed text keyed by a stable kind:
 * server text, SDK messages, the key and the token are never displayed.
 */

export type FailureKind =
  | "invalid_link"
  | "insecure_context"
  | "unsupported_browser"
  | "mic_denied"
  | "mic_not_found"
  | "mic_in_use"
  | "mic_error"
  | "link_gone"
  | "rate_limited"
  | "rejected_request"
  | "server_error"
  | "network"
  | "bad_response"
  | "connect_failed"
  | "connect_refused"
  | "room_full"
  | "duplicate_identity"
  | "connection_lost";

export type EndKind = "hangup" | "agent_ended" | "removed";

export const GONE_MESSAGE = "Ce lien d'appel a expiré ou a déjà été utilisé. Demandez un nouvel appel.";

const FAILURES = new Map<FailureKind, string>([
  ["invalid_link", "Ce lien d'appel est incomplet. Ouvrez le lien tel qu'il vous a été envoyé, ou demandez un nouvel appel."],
  ["insecure_context", "HTTPS requis : le navigateur n'autorise le microphone que sur une page sécurisée. Ouvrez le lien en https://."],
  ["unsupported_browser", "Ce navigateur ne peut pas passer un appel vocal. Essayez Safari, Chrome, Firefox ou Edge à jour. Rouvrez le lien d'origine reçu dans Slack (depuis le message, pas depuis cette page) : l'adresse de cette page ne contient plus la clé."],
  ["mic_denied", "L'accès au microphone est refusé. Autorisez-le pour ce site dans les réglages du navigateur, puis touchez « Réessayer » : le lien n'a pas été utilisé. Si la page est ouverte dans l'application Slack, rouvrez le lien d'origine du message dans Safari ou Chrome."],
  ["mic_not_found", "Aucun microphone n'a été trouvé. Branchez-en un, puis touchez « Réessayer » : le lien n'a pas été utilisé."],
  ["mic_in_use", "Le microphone est utilisé par une autre application. Fermez-la, puis touchez « Réessayer » : le lien n'a pas été utilisé."],
  ["mic_error", "Le microphone n'a pas pu être activé. Touchez « Réessayer » : le lien n'a pas été utilisé."],
  ["link_gone", GONE_MESSAGE],
  ["rate_limited", "Trop de tentatives. Patientez un instant, puis redemandez un appel si le lien ne fonctionne plus."],
  ["rejected_request", "Le lien d'appel n'est pas valide. Demandez un nouvel appel."],
  ["server_error", "Le serveur a rencontré une erreur. Réessayez dans un instant ; si le lien a déjà été utilisé, demandez un nouvel appel."],
  ["network", "Impossible de joindre le serveur. Vérifiez votre connexion, puis touchez « Réessayer » ; si le lien a déjà été utilisé, demandez un nouvel appel."],
  ["bad_response", "Réponse inattendue du serveur : la connexion n'a pas été établie. Demandez un nouvel appel."],
  ["connect_failed", "La connexion à l'appel a échoué. Vérifiez votre réseau, puis touchez « Réessayer »."],
  ["connect_refused", "La connexion à l'appel a été refusée. Cet appel est peut-être déjà en cours dans un autre onglet ou appareil : fermez-le, puis touchez « Réessayer »."],
  ["room_full", "Cet appel est déjà en cours dans un autre onglet ou appareil."],
  ["duplicate_identity", "Cet appel a été rejoint depuis un autre onglet ou appareil. Celui-ci a été déconnecté."],
  ["connection_lost", "La connexion a été interrompue et l'appel est terminé. Demandez un nouvel appel."],
]);

const ENDS = new Map<EndKind, string>([
  ["hangup", "Vous avez raccroché."],
  ["agent_ended", "L'assistant ou le serveur a mis fin à l'appel."],
  ["removed", "L'appel a été terminé."],
]);

export function failureMessage(kind: FailureKind, retryAfterS?: number): string {
  const base = FAILURES.get(kind) ?? "Une erreur est survenue.";
  if (kind === "rate_limited" && retryAfterS !== undefined) {
    return `Trop de tentatives. Patientez ${retryAfterS} s, puis redemandez un appel si le lien ne fonctionne plus.`;
  }
  return base;
}

export function endMessage(kind: EndKind): string {
  return ENDS.get(kind) ?? "L'appel est terminé.";
}

/** Kinds for which the key (or the token) is still usable: the user may touch « Réessayer ». */
const RETRYABLE = new Set<FailureKind>([
  "mic_denied",
  "mic_not_found",
  "mic_in_use",
  "mic_error",
  "network",
  "connect_failed",
  "connect_refused",
]);

export function isRetryable(kind: FailureKind): boolean {
  return RETRYABLE.has(kind);
}
