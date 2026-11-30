/**
 * Provider cards: conversion with the API model, client validation mirroring the server rules
 * (http/https URL without credentials, query or fragment; voice only for TTS) and dirty tracking.
 * There is no API key anywhere in this module: keys live in the server environment.
 */

import type { components } from "@/api/schema";
import { type FieldErrors, type FieldSpec, hasForbiddenChars } from "@/lib/fields";
import { charCount } from "@/lib/format";

export type ProviderKind = components["schemas"]["ProviderKind"];
export type ProviderPreset = components["schemas"]["ProviderPreset"];
export type ProviderIn = components["schemas"]["ProviderIn"];
export type ProviderOut = components["schemas"]["ProviderOut"];
export type ProviderTestResult = components["schemas"]["ProviderTestResult"];

export const PROVIDER_LIMITS = { baseUrl: 500, model: 200, voice: 100 } as const;

/** Display order of the cards. */
export const PROVIDER_KINDS: readonly ProviderKind[] = ["llm", "stt", "tts"];

export const PROVIDER_FIELDS = ["preset", "base_url", "model", "voice"] as const;

export const KIND_TITLES: ReadonlyMap<string, string> = new Map<string, string>([
  ["llm", "LLM : modèle de langage"],
  ["stt", "STT : reconnaissance vocale"],
  ["tts", "TTS : synthèse vocale"],
]);

export const KIND_SHORT: ReadonlyMap<string, string> = new Map<string, string>([
  ["llm", "LLM"],
  ["stt", "STT"],
  ["tts", "TTS"],
]);

/** The environment variable that holds the key of each provider (names, never values). */
export const KEY_ENV_VARS: ReadonlyMap<string, string> = new Map<string, string>([
  ["llm", "LLM_API_KEY"],
  ["stt", "STT_API_KEY"],
  ["tts", "TTS_API_KEY"],
]);

/** What the first measure of a test means, by kind (STT has none). */
export const FIRST_BYTE_LABELS: ReadonlyMap<string, string> = new Map<string, string>([
  ["llm", "Premier jeton"],
  ["tts", "Premier octet audio"],
]);

export const PRESET_INFO: ReadonlyMap<ProviderPreset, { label: string; help: string }> = new Map<
  ProviderPreset,
  { label: string; help: string }
>([
  [
    "cloud-start",
    {
      label: "Cloud (démarrage)",
      help: "Le LLM passe par OpenRouter ; STT et TTS utilisent un endpoint cloud compatible OpenAI à renseigner. Il suffit de choisir un modèle et de définir la clé dans l'environnement du serveur.",
    },
  ],
  [
    "local",
    {
      label: "Local",
      help: "Modèles hébergés chez vous : Ollama pour le LLM, Speaches (faster-whisper, Kokoro ou Piper) pour STT et TTS, avec les adresses et la voix par défaut documentées dans docs/providers.md. Les valeurs réellement utilisées sont affichées sous le formulaire. Aucune clé n'est exigée pour un endpoint local.",
    },
  ],
  [
    "mixed",
    {
      label: "Mixte",
      help: "Un mélange, par exemple un LLM cloud avec STT et TTS locaux. Aucune valeur par défaut : renseignez l'adresse et le modèle de chaque fournisseur.",
    },
  ],
  [
    "custom",
    {
      label: "Personnalisé",
      help: "Un endpoint compatible OpenAI de votre choix. Aucune valeur par défaut : renseignez l'adresse et le modèle.",
    },
  ],
]);

export const PRESET_ORDER: readonly ProviderPreset[] = ["cloud-start", "local", "mixed", "custom"];

export interface ProviderForm {
  preset: ProviderPreset;
  base_url: string;
  model: string;
  voice: string;
}

/** The stored values (not the effective ones): an empty field means "use the environment or preset". */
export function toProviderForm(provider: ProviderOut): ProviderForm {
  return {
    preset: provider.preset,
    base_url: provider.base_url ?? "",
    model: provider.model ?? "",
    voice: provider.voice ?? "",
  };
}

const URL_MESSAGE =
  "Adresse non valide : utilisez http:// ou https://, sans identifiant, sans paramètre ni fragment.";

/** Returns a French message, or undefined when the URL is acceptable (empty is acceptable). */
export function validateBaseUrl(value: string): string | undefined {
  const url = value.trim();
  if (url.length === 0) return undefined;
  if (charCount(url) > PROVIDER_LIMITS.baseUrl) {
    return `L'adresse ne peut pas dépasser ${PROVIDER_LIMITS.baseUrl} caractères.`;
  }
  if (hasForbiddenChars(url) || /\s/.test(url)) return URL_MESSAGE;
  if (!/^https?:\/\//i.test(url)) return URL_MESSAGE;
  let parsed: URL;
  try {
    parsed = new URL(url);
  } catch {
    return URL_MESSAGE;
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return URL_MESSAGE;
  if (parsed.hostname === "") return URL_MESSAGE;
  if (parsed.username !== "" || parsed.password !== "") {
    return "L'adresse ne doit pas contenir d'identifiants : la clé se définit dans l'environnement du serveur.";
  }
  if (parsed.search !== "" || parsed.hash !== "" || url.includes("?") || url.includes("#")) {
    return URL_MESSAGE;
  }
  return undefined;
}

export function validateProvider(kind: ProviderKind, form: ProviderForm): FieldErrors {
  const errors = new Map<string, string>();
  if (!PRESET_INFO.has(form.preset)) errors.set("preset", "Choisissez un preset.");
  const urlError = validateBaseUrl(form.base_url);
  if (urlError) errors.set("base_url", urlError);
  const model = form.model.trim();
  if (charCount(model) > PROVIDER_LIMITS.model) {
    errors.set("model", `Le modèle ne peut pas dépasser ${PROVIDER_LIMITS.model} caractères.`);
  } else if (hasForbiddenChars(model)) {
    errors.set("model", "Le modèle contient des caractères de contrôle ou invisibles.");
  }
  const voice = form.voice.trim();
  // The voice input only exists for TTS: a legacy value kept for llm/stt is not rendered, so it
  // is neither validated nor sent (the body drops it).
  if (kind === "tts") {
    if (charCount(voice) > PROVIDER_LIMITS.voice) {
      errors.set("voice", `La voix ne peut pas dépasser ${PROVIDER_LIMITS.voice} caractères.`);
    } else if (hasForbiddenChars(voice)) {
      errors.set("voice", "La voix contient des caractères de contrôle ou invisibles.");
    }
  }
  return errors;
}

/** The request body: blank values become null (fall back to environment or preset). No key field. */
export function toProviderBody(kind: ProviderKind, form: ProviderForm): ProviderIn | undefined {
  if (validateProvider(kind, form).size > 0) return undefined;
  const orNull = (value: string): string | null => {
    const trimmed = value.trim();
    return trimmed === "" ? null : trimmed;
  };
  return {
    preset: form.preset,
    base_url: orNull(form.base_url),
    model: orNull(form.model),
    voice: kind === "tts" ? orNull(form.voice) : null,
  };
}

export function isProviderDirty(kind: ProviderKind, saved: ProviderForm, current: ProviderForm): boolean {
  return (
    saved.preset !== current.preset ||
    saved.base_url.trim() !== current.base_url.trim() ||
    saved.model.trim() !== current.model.trim() ||
    (kind === "tts" && saved.voice.trim() !== current.voice.trim())
  );
}

export function providerFocusId(kind: ProviderKind, field: string): string {
  return `provider-${kind}-${field}`;
}

export const PROVIDER_SERVER_SPEC: FieldSpec = {
  allowed: new Set<string>(PROVIDER_FIELDS),
  fallback: new Map<string, string>([
    ["preset", "Preset non reconnu."],
    ["base_url", URL_MESSAGE],
    ["model", "Modèle non valide."],
    ["voice", "Voix non valide."],
  ]),
  valueError: new Map<string, string>([
    ["base_url", URL_MESSAGE],
    ["model", "Modèle non valide : caractères de contrôle ou invisibles interdits."],
    ["voice", "Voix non valide : réservée au TTS, sans caractères de contrôle ou invisibles."],
  ]),
};

/** The API stores a probe result unless the configuration changed during the test. */
export function isStoredTest(result: ProviderTestResult): boolean {
  return !(result.detail ?? "").includes("result not stored");
}

/** French text for the outcome of a status code on the test route. */
export function testFailureMessage(status: number, fallback: string): string {
  if (status === 409) return "Un test est déjà en cours pour ce fournisseur : patientez, puis réessayez.";
  return fallback;
}
