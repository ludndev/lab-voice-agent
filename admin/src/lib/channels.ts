/** Channels page logic: state wording and the fixed reference texts. Lookup tables are `Map`s. */

import type { components } from "@/api/schema";

export type ChannelStatus = components["schemas"]["ChannelStatus"];
export type SlackEnvPresence = components["schemas"]["SlackEnvPresence"];

export const CHANNEL_LABELS: ReadonlyMap<string, string> = new Map<string, string>([
  ["slack", "Slack"],
  ["web", "Web (navigateur)"],
]);

/** Display name: the known label, else the name the server gave (plain text, capped). */
export function channelLabel(name: string): string {
  return CHANNEL_LABELS.get(name) ?? (name.length > 40 ? `${name.slice(0, 39)}…` : name);
}

export type ChannelState = { tone: "ok" | "ko" | "neutral"; label: string };

/** `connected`: true connected, false disconnected, null unknown or not configured. */
export function channelState(connected: boolean | null): ChannelState {
  if (connected === true) return { tone: "ok", label: "Connecté" };
  if (connected === false) return { tone: "ko", label: "Déconnecté" };
  return { tone: "neutral", label: "Non configuré ou inconnu" };
}

/** Slack variables whose presence the API reports (booleans only), in display order. */
export const SLACK_VARIABLES: readonly { key: keyof SlackEnvPresence; env: string; role: string }[] = [
  { key: "bot_token", env: "SLACK_BOT_TOKEN", role: "jeton du bot (xoxb-…)" },
  { key: "app_token", env: "SLACK_APP_TOKEN", role: "jeton d'application Socket Mode (xapp-…)" },
  { key: "signing_secret", env: "SLACK_SIGNING_SECRET", role: "secret de signature" },
];

export const SLACK_STEPS: readonly string[] = [
  "Créer l'application Slack depuis le manifest : sur api.slack.com/apps, « Create New App », « From a manifest », puis coller le contenu de backend/src/voicelab/channels/slack/manifest.yaml.",
  "Vérifier les scopes du bot déclarés par le manifest : calls:read, calls:write, commands, chat:write, im:write, users:read. Après toute modification de scope, réinstaller l'application.",
  "Installer l'application dans le workspace (« Install App ») et copier le jeton du bot (commence par xoxb-).",
  "Dans « Basic Information », « App-Level Tokens », générer un jeton avec le scope connections:write (Socket Mode) : c'est le jeton d'application (commence par xapp-).",
  "Définir dans l'environnement du serveur SLACK_BOT_TOKEN, SLACK_APP_TOKEN, SLACK_SIGNING_SECRET et SLACK_ALLOWED_USER_IDS (identifiants Slack des personnes autorisées, séparés par des virgules).",
  "Redémarrer l'API : les variables d'environnement ne sont lues qu'au démarrage. L'état du canal ci-dessus passe à « Connecté ».",
];

export const SLACK_DOCS: readonly string[] = [
  "docs/spike-slack-calls.md",
  "backend/src/voicelab/channels/slack/manifest.yaml",
  "docs/admin-pages.md",
];
