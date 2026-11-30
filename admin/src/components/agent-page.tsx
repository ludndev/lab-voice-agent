"use client";

import { useState } from "react";
import { ActionStatus, Notice, ResourceView } from "@/components/ui/feedback";
import { Button, CONTROL_CLASS, Field, FieldGroup } from "@/components/ui/form";
import {
  AGENT_FIELDS,
  AGENT_FOCUS_IDS,
  AGENT_LIMITS,
  AGENT_SERVER_SPEC,
  type AgentForm,
  type AgentLanguage,
  type AgentProfileIn,
  type AgentProfileOut,
  KNOWN_TOOLS,
  LANGUAGE_LABELS,
  TOOL_INFO_BY_NAME,
  isAgentDirty,
  parseDuration,
  toAgentBody,
  toAgentForm,
  toggleTool,
  validateAgent,
} from "@/lib/agent-form";
import {
  type FieldErrors,
  NO_ERRORS,
  firstInvalid,
  mapIssues,
  valuesAfterSave,
  withoutError,
} from "@/lib/fields";
import { charCount, formatDuration } from "@/lib/format";
import { useFocusOn, usePut, useResource, useUnsavedGuard } from "@/lib/hooks";
import { callApi } from "@/lib/request";

const loadAgent = (signal: AbortSignal) => callApi((client) => client.GET("/v1/agent", { signal }));
const saveAgent = (body: AgentProfileIn) =>
  callApi((client) => client.PUT("/v1/agent", { body }));

export function AgentPage() {
  const { state, reload } = useResource(loadAgent);
  return (
    <>
      <h1 className="text-2xl font-semibold">Agent</h1>
      <p className="mt-2 max-w-prose text-muted">
        Profil de l&apos;agent vocal : ces réglages sont lus au début de chaque appel.
      </p>
      <div className="mt-6">
        <ResourceView state={state} reload={reload} what="le profil de l'agent">
          {(profile) => <AgentFormView profile={profile} />}
        </ResourceView>
      </div>
    </>
  );
}

const ORDER: readonly string[] = AGENT_FIELDS;

function AgentFormView({ profile }: Readonly<{ profile: AgentProfileOut }>) {
  const [saved, setSaved] = useState<AgentForm>(() => toAgentForm(profile));
  const [values, setValues] = useState<AgentForm>(saved);
  const [errors, setErrors] = useState<FieldErrors>(NO_ERRORS);
  const [formError, setFormError] = useState<string>();
  const [focus, setFocus] = useState<{ id: string; n: number }>();
  const [justSaved, setJustSaved] = useState(false);
  const put = usePut<AgentProfileIn, AgentProfileOut>(saveAgent);

  const dirty = isAgentDirty(saved, values);
  useUnsavedGuard(dirty);
  useFocusOn(focus);

  const saving = put.state.status === "running";

  const focusFirst = (found: FieldErrors) => {
    const field = firstInvalid(ORDER, found);
    const id = field === undefined ? undefined : AGENT_FOCUS_IDS.get(field);
    if (id) setFocus((previous) => ({ id, n: (previous?.n ?? 0) + 1 }));
  };

  const edit = (patch: Partial<AgentForm>, field: string) => {
    setValues((current) => ({ ...current, ...patch }));
    setErrors((current) => withoutError(current, field));
    setFormError(undefined);
    setJustSaved(false);
  };

  const submit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (saving) return;
    setJustSaved(false);
    const found = validateAgent(values);
    const body = toAgentBody(values);
    const snapshot = values;
    if (!body) {
      setErrors(found);
      setFormError(
        found.size === 1 ? "Le formulaire contient une erreur." : `Le formulaire contient ${found.size} erreurs.`,
      );
      focusFirst(found);
      return;
    }
    setErrors(NO_ERRORS);
    setFormError(undefined);
    const result = await put.run(body);
    if (!result) return;
    if (result.ok) {
      const next = toAgentForm(result.data);
      setSaved(next);
      // Keep what was typed while the request was in flight (the form then stays dirty).
      setValues((current) => valuesAfterSave(snapshot, current, next));
      setJustSaved(true);
      return;
    }
    if (result.aborted) return;
    if (result.status === 422) {
      const mapped = mapIssues(result.issues, AGENT_SERVER_SPEC);
      setErrors(mapped.errors);
      setFormError(
        mapped.errors.size > 0 && !mapped.unmapped
          ? "Le serveur a refusé certaines valeurs."
          : result.message,
      );
      focusFirst(mapped.errors);
      return;
    }
    setFormError(result.message);
  };

  const reset = () => {
    setValues(saved);
    setErrors(NO_ERRORS);
    setFormError(undefined);
    setJustSaved(false);
  };

  const promptLength = charCount(values.system_prompt.trim());
  const greetingLength = charCount(values.greeting.trim());
  const duration = parseDuration(values.max_duration_s);
  const statusText = saving
    ? "Enregistrement…"
    : justSaved
      ? "Profil enregistré. Les changements s'appliquent aux prochains appels."
      : undefined;

  return (
    <form onSubmit={(event) => void submit(event)} noValidate className="max-w-3xl space-y-6">
      <Notice tone="info">
        Les changements s&apos;appliquent aux <strong>prochains appels</strong> : un appel déjà en
        cours garde la configuration qu&apos;il a reçue au départ. Le prompt système est transmis tel
        quel au modèle.
      </Notice>

      <Field
        id="agent-name"
        label="Nom"
        description={`Nom de l'agent (jusqu'à ${AGENT_LIMITS.name} caractères).`}
        error={errors.get("name")}
      >
        {(props) => (
          <input
            {...props}
            type="text"
            autoComplete="off"
            value={values.name}
            onChange={(event) => edit({ name: event.target.value }, "name")}
            className={CONTROL_CLASS}
          />
        )}
      </Field>

      <Field
        id="agent-language"
        label="Langue"
        description="Langue de l'agent : elle choisit aussi la langue de reconnaissance vocale et la voix par défaut."
        error={errors.get("language")}
      >
        {(props) => (
          <select
            {...props}
            value={values.language}
            onChange={(event) => edit({ language: event.target.value as AgentLanguage }, "language")}
            className={CONTROL_CLASS}
          >
            {Array.from(LANGUAGE_LABELS, ([code, label]) => (
              <option key={code} value={code}>
                {label}
              </option>
            ))}
          </select>
        )}
      </Field>

      <Field
        id="agent-system-prompt"
        label="Prompt système"
        description="Instructions données au modèle au début de chaque appel."
        counter={`${promptLength} / ${AGENT_LIMITS.systemPrompt} caractères`}
        error={errors.get("system_prompt")}
      >
        {(props) => (
          <textarea
            {...props}
            rows={12}
            value={values.system_prompt}
            onChange={(event) => edit({ system_prompt: event.target.value }, "system_prompt")}
            className={`${CONTROL_CLASS} font-mono text-sm`}
          />
        )}
      </Field>

      <Field
        id="agent-greeting"
        label="Message d'accueil"
        description="Première phrase prononcée par l'agent."
        counter={`${greetingLength} / ${AGENT_LIMITS.greeting} caractères`}
        error={errors.get("greeting")}
      >
        {(props) => (
          <textarea
            {...props}
            rows={3}
            value={values.greeting}
            onChange={(event) => edit({ greeting: event.target.value }, "greeting")}
            className={CONTROL_CLASS}
          />
        )}
      </Field>

      <Field
        id="agent-max-duration"
        label="Durée maximale (secondes)"
        description={`Entre ${AGENT_LIMITS.minDurationS} et ${AGENT_LIMITS.maxDurationS} secondes. L'appel est coupé à l'expiration.${
          duration !== undefined ? ` Soit ${formatDuration(duration)}.` : ""
        }`}
        error={errors.get("max_duration_s")}
      >
        {(props) => (
          <input
            {...props}
            type="number"
            inputMode="numeric"
            min={AGENT_LIMITS.minDurationS}
            max={AGENT_LIMITS.maxDurationS}
            step={1}
            value={values.max_duration_s}
            onChange={(event) => edit({ max_duration_s: event.target.value }, "max_duration_s")}
            className={`${CONTROL_CLASS} sm:max-w-48`}
          />
        )}
      </Field>

      <FieldGroup
        id="agent-tools"
        legend="Outils"
        description="Actions que l'agent peut déclencher pendant l'appel."
        error={errors.get("tools")}
      >
        {KNOWN_TOOLS.map((tool, index) => {
          const info = TOOL_INFO_BY_NAME.get(tool);
          const id = `agent-tool-${index}`;
          return (
            <div key={tool} className="flex items-start gap-3">
              <input
                id={id}
                type="checkbox"
                checked={values.tools.includes(tool)}
                onChange={(event) => edit({ tools: toggleTool(values.tools, tool, event.target.checked) }, "tools")}
                aria-describedby={`${id}-desc`}
                className="mt-1 size-5 accent-accent"
              />
              <div>
                <label htmlFor={id} className="font-medium">
                  {info?.label ?? tool}
                </label>
                <p id={`${id}-desc`} className="text-sm text-muted">
                  {info?.description}
                </p>
              </div>
            </div>
          );
        })}
      </FieldGroup>

      <div className="space-y-2">
        <div className="flex flex-wrap items-center gap-3">
          <Button type="submit" variant="primary" inactive={saving}>
            {saving ? "Enregistrement…" : "Enregistrer"}
          </Button>
          <Button inactive={!dirty || saving} onClick={reset}>
            Annuler les modifications
          </Button>
          {dirty ? <span className="text-sm text-muted">Modifications non enregistrées.</span> : null}
        </div>
        <ActionStatus status={statusText} alert={formError} />
      </div>
    </form>
  );
}
