/**
 * Agent profile form: conversion with the API model, client validation (mirrors the server
 * bounds of `docs/api-routes.md`; the server stays authoritative) and dirty tracking.
 */

import type { components } from "@/api/schema";
import { type FieldErrors, type FieldSpec } from "@/lib/fields";
import { charCount } from "@/lib/format";

export type AgentTool = components["schemas"]["AgentTool"];
export type AgentLanguage = components["schemas"]["AgentLanguage"];
export type AgentProfileIn = components["schemas"]["AgentProfileIn"];
export type AgentProfileOut = components["schemas"]["AgentProfileOut"];

export const AGENT_LIMITS = {
  name: 100,
  systemPrompt: 20000,
  greeting: 1000,
  minDurationS: 30,
  maxDurationS: 3600,
} as const;

/** Form order = tab order = order of the focus on the first invalid field. */
export const AGENT_FIELDS = [
  "name",
  "language",
  "system_prompt",
  "greeting",
  "max_duration_s",
  "tools",
] as const;
export type AgentField = (typeof AGENT_FIELDS)[number];

/** DOM id of the element that receives focus, by field (the tools group focuses its first box). */
export const AGENT_FOCUS_IDS = new Map<string, string>([
  ["name", "agent-name"],
  ["language", "agent-language"],
  ["system_prompt", "agent-system-prompt"],
  ["greeting", "agent-greeting"],
  ["max_duration_s", "agent-max-duration"],
  ["tools", "agent-tool-0"],
]);

/** Known tools. `Record<AgentTool, ...>` fails to compile when the API adds a tool. */
const TOOL_INFO: Record<AgentTool, { label: string; description: string }> = {
  end_call: {
    label: "Terminer l'appel",
    description: "L'agent peut raccrocher lorsque la conversation est terminée.",
  },
  get_current_time: {
    label: "Donner l'heure",
    description: "L'agent peut annoncer la date et l'heure courantes.",
  },
};

export const KNOWN_TOOLS: readonly AgentTool[] = Object.keys(TOOL_INFO) as AgentTool[];
export const TOOL_INFO_BY_NAME: ReadonlyMap<AgentTool, { label: string; description: string }> =
  new Map(KNOWN_TOOLS.map((tool) => [tool, TOOL_INFO[tool]]));

export const LANGUAGE_LABELS: ReadonlyMap<AgentLanguage, string> = new Map<AgentLanguage, string>([
  ["fr", "Français"],
  ["en", "English"],
]);

export interface AgentForm {
  name: string;
  language: AgentLanguage;
  system_prompt: string;
  greeting: string;
  /** Kept as text while typing; parsed by `parseDuration`. */
  max_duration_s: string;
  tools: readonly AgentTool[];
}

export function toAgentForm(profile: AgentProfileOut): AgentForm {
  return {
    name: profile.name,
    language: profile.language,
    system_prompt: profile.system_prompt,
    greeting: profile.greeting,
    max_duration_s: String(profile.max_duration_s),
    tools: orderedTools(profile.tools),
  };
}

/** Known tools in a stable order, duplicates and unknown names removed. */
export function orderedTools(tools: readonly string[]): AgentTool[] {
  const wanted = new Set<string>(tools);
  return KNOWN_TOOLS.filter((tool) => wanted.has(tool));
}

/** Integer seconds, or undefined when the text is not a plain non-negative integer. */
export function parseDuration(text: string): number | undefined {
  const trimmed = text.trim();
  if (!/^\d{1,6}$/.test(trimmed)) return undefined;
  return Number(trimmed);
}

export function validateAgent(form: AgentForm): FieldErrors {
  const errors = new Map<string, string>();
  const name = form.name.trim();
  if (name.length === 0) errors.set("name", "Saisissez un nom.");
  else if (charCount(name) > AGENT_LIMITS.name) {
    errors.set("name", `Le nom ne peut pas dépasser ${AGENT_LIMITS.name} caractères.`);
  }
  if (form.language !== "fr" && form.language !== "en") {
    errors.set("language", "Choisissez une langue : français ou anglais.");
  }
  const prompt = form.system_prompt.trim();
  if (prompt.length === 0) errors.set("system_prompt", "Saisissez le prompt système.");
  else if (charCount(prompt) > AGENT_LIMITS.systemPrompt) {
    errors.set(
      "system_prompt",
      `Le prompt système ne peut pas dépasser ${AGENT_LIMITS.systemPrompt} caractères.`,
    );
  }
  const greeting = form.greeting.trim();
  if (greeting.length === 0) errors.set("greeting", "Saisissez le message d'accueil.");
  else if (charCount(greeting) > AGENT_LIMITS.greeting) {
    errors.set(
      "greeting",
      `Le message d'accueil ne peut pas dépasser ${AGENT_LIMITS.greeting} caractères.`,
    );
  }
  const duration = parseDuration(form.max_duration_s);
  if (
    duration === undefined ||
    duration < AGENT_LIMITS.minDurationS ||
    duration > AGENT_LIMITS.maxDurationS
  ) {
    errors.set(
      "max_duration_s",
      `Saisissez un nombre entier de secondes entre ${AGENT_LIMITS.minDurationS} et ${AGENT_LIMITS.maxDurationS}.`,
    );
  }
  return errors;
}

/** The request body, or undefined when the form does not validate. */
export function toAgentBody(form: AgentForm): AgentProfileIn | undefined {
  if (validateAgent(form).size > 0) return undefined;
  return {
    name: form.name.trim(),
    language: form.language,
    system_prompt: form.system_prompt.trim(),
    greeting: form.greeting.trim(),
    max_duration_s: parseDuration(form.max_duration_s) ?? AGENT_LIMITS.minDurationS,
    tools: orderedTools(form.tools),
  };
}

/** Durations compare as numbers ("0600" equals "600"); unparsable text compares as trimmed text. */
function sameDuration(a: string, b: string): boolean {
  const x = parseDuration(a);
  const y = parseDuration(b);
  return x !== undefined && y !== undefined ? x === y : a.trim() === b.trim();
}

/** True when `current` differs from the last saved form (tools compared as a set, text trimmed). */
export function isAgentDirty(saved: AgentForm, current: AgentForm): boolean {
  return (
    saved.name.trim() !== current.name.trim() ||
    saved.language !== current.language ||
    saved.system_prompt.trim() !== current.system_prompt.trim() ||
    saved.greeting.trim() !== current.greeting.trim() ||
    !sameDuration(saved.max_duration_s, current.max_duration_s) ||
    orderedTools(saved.tools).join(",") !== orderedTools(current.tools).join(",")
  );
}

export function toggleTool(tools: readonly AgentTool[], tool: AgentTool, on: boolean): AgentTool[] {
  const next = new Set<string>(tools);
  if (on) next.add(tool);
  else next.delete(tool);
  return orderedTools([...next]);
}

/** Server issues that can be attached to an input (anything else is a form-level error). */
export const AGENT_SERVER_SPEC: FieldSpec = {
  allowed: new Set<string>(AGENT_FIELDS),
  fallback: new Map<string, string>([
    ["name", "Nom non valide."],
    ["language", "Langue non reconnue."],
    ["system_prompt", "Prompt système non valide."],
    ["greeting", "Message d'accueil non valide."],
    ["max_duration_s", "Durée non valide."],
    ["tools", "Outil non reconnu."],
  ]),
};
