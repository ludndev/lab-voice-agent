"use client";

import { useState } from "react";
import { ActionStatus, Badge, Notice, ResourceView } from "@/components/ui/feedback";
import { Button, CONTROL_CLASS, Field } from "@/components/ui/form";
import {
  type FieldErrors,
  NO_ERRORS,
  firstInvalid,
  mapIssues,
  valuesAfterSave,
  withoutError,
} from "@/lib/fields";
import { formatDateTime, formatMs, safeText } from "@/lib/format";
import { useFocusOn, usePut, useRequest, useResource, useUnsavedGuard } from "@/lib/hooks";
import {
  FIRST_BYTE_LABELS,
  KEY_ENV_VARS,
  KIND_SHORT,
  KIND_TITLES,
  PRESET_INFO,
  PRESET_ORDER,
  PROVIDER_FIELDS,
  PROVIDER_KINDS,
  PROVIDER_LIMITS,
  PROVIDER_SERVER_SPEC,
  type ProviderForm,
  type ProviderIn,
  type ProviderKind,
  type ProviderOut,
  type ProviderPreset,
  type ProviderTestResult,
  isProviderDirty,
  isStoredTest,
  providerFocusId,
  testFailureMessage,
  toProviderBody,
  toProviderForm,
  validateProvider,
} from "@/lib/provider-form";
import { callApi } from "@/lib/request";

const loadProviders = (signal: AbortSignal) =>
  callApi((client) => client.GET("/v1/providers", { signal }));

export function ProvidersPage() {
  const { state, reload } = useResource(loadProviders);
  return (
    <>
      <h1 className="text-2xl font-semibold">Providers</h1>
      <p className="mt-2 max-w-prose text-muted">
        Modèles utilisés par l&apos;agent : LLM, reconnaissance vocale (STT) et synthèse vocale
        (TTS). Les clés d&apos;API se définissent dans l&apos;environnement du serveur, jamais ici.
      </p>
      <div className="mt-6">
        <ResourceView state={state} reload={reload} what="les providers">
          {(list) => (
            <div className="grid max-w-3xl grid-cols-[minmax(0,1fr)] gap-6">
              {PROVIDER_KINDS.map((kind) => {
                const provider = list.providers.find((entry) => entry.kind === kind);
                return provider ? (
                  <ProviderCard key={kind} kind={kind} initial={provider} />
                ) : (
                  <p key={kind} role="alert" className="text-danger">
                    Le provider {KIND_SHORT.get(kind)} est absent de la réponse de l&apos;API.
                  </p>
                );
              })}
            </div>
          )}
        </ResourceView>
      </div>
    </>
  );
}

const ORDER: readonly string[] = PROVIDER_FIELDS;

function ProviderCard({ kind, initial }: Readonly<{ kind: ProviderKind; initial: ProviderOut }>) {
  const [view, setView] = useState<ProviderOut>(initial);
  const [saved, setSaved] = useState<ProviderForm>(() => toProviderForm(initial));
  const [values, setValues] = useState<ProviderForm>(saved);
  const [errors, setErrors] = useState<FieldErrors>(NO_ERRORS);
  const [formError, setFormError] = useState<string>();
  const [justSaved, setJustSaved] = useState(false);
  const [focus, setFocus] = useState<{ id: string; n: number }>();

  const put = usePut<ProviderIn, ProviderOut>((body) =>
    callApi((client) => client.PUT("/v1/providers/{kind}", { params: { path: { kind } }, body })),
  );
  const probe = useRequest<undefined, ProviderTestResult>(() =>
    callApi((client) => client.POST("/v1/providers/{kind}/test", { params: { path: { kind } } })),
  );

  const dirty = isProviderDirty(kind, saved, values);
  useUnsavedGuard(dirty);
  useFocusOn(focus);

  const saving = put.state.status === "running";
  const testing = probe.state.status === "running";
  const title = KIND_TITLES.get(kind) ?? kind;
  const headingId = `provider-${kind}-title`;
  const field = (name: string) => providerFocusId(kind, name);

  const focusFirst = (found: FieldErrors) => {
    const name = firstInvalid(ORDER, found);
    if (name !== undefined) setFocus((previous) => ({ id: field(name), n: (previous?.n ?? 0) + 1 }));
  };

  const edit = (patch: Partial<ProviderForm>, name: string) => {
    setValues((current) => ({ ...current, ...patch }));
    setErrors((current) => withoutError(current, name));
    setFormError(undefined);
    setJustSaved(false);
  };

  const submit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (saving) return;
    setJustSaved(false);
    const found = validateProvider(kind, values);
    const body = toProviderBody(kind, values);
    const snapshot = values;
    if (!body) {
      setErrors(found);
      setFormError(found.size === 1 ? "Le formulaire contient une erreur." : `Le formulaire contient ${found.size} erreurs.`);
      focusFirst(found);
      return;
    }
    setErrors(NO_ERRORS);
    setFormError(undefined);
    const result = await put.run(body);
    if (!result) return;
    if (result.ok) {
      const next = toProviderForm(result.data);
      // The previous test described the previous configuration: clear it and its live message.
      setView({ ...result.data, last_test: null });
      probe.reset();
      setSaved(next);
      // Keep what was typed while the request was in flight (the form then stays dirty).
      setValues((current) => valuesAfterSave(snapshot, current, next));
      setJustSaved(true);
      return;
    }
    if (result.aborted) return;
    if (result.status === 422) {
      const mapped = mapIssues(result.issues, PROVIDER_SERVER_SPEC);
      setErrors(mapped.errors);
      setFormError(
        mapped.errors.size > 0 && !mapped.unmapped ? "Le serveur a refusé certaines valeurs." : result.message,
      );
      focusFirst(mapped.errors);
      return;
    }
    setFormError(result.message);
  };

  const runTest = async () => {
    if (testing) return;
    const result = await probe.run(undefined);
    // A result the API did not store (configuration changed during the test) is not promoted.
    if (result?.ok && isStoredTest(result.data)) {
      setView((current) => ({ ...current, last_test: result.data }));
    }
  };

  const reset = () => {
    setValues(saved);
    setErrors(NO_ERRORS);
    setFormError(undefined);
    setJustSaved(false);
  };

  const preset = PRESET_INFO.get(values.preset);
  const keyVar = KEY_ENV_VARS.get(kind) ?? "";

  const saveStatus = saving ? "Enregistrement…" : justSaved ? "Configuration enregistrée." : undefined;

  let testStatus: string | undefined;
  let testAlert: string | undefined;
  if (probe.state.status === "running") testStatus = "Test en cours…";
  else if (probe.state.status === "done") {
    const data = probe.state.data;
    if (data.ok) testStatus = `Test réussi${data.latency_ms != null ? ` en ${formatMs(data.latency_ms)}` : ""}.`;
    else testAlert = "Le test a échoué : voir le détail ci-dessous.";
  } else if (probe.state.status === "error" && !probe.state.error.aborted) {
    testAlert = testFailureMessage(probe.state.error.status, probe.state.error.message);
  }

  return (
    <section aria-labelledby={headingId} className="space-y-4 rounded-lg border border-border p-4">
      <h2 id={headingId} className="text-lg font-semibold">
        {title}
      </h2>

      {view.warning ? (
        <Notice tone="warn" role="alert">
          <strong>Attention : </strong>
          {safeText(view.warning, 400)}
        </Notice>
      ) : null}

      <form onSubmit={(event) => void submit(event)} noValidate className="space-y-4">
        <Field
          id={field("preset")}
          label="Preset"
          description={preset?.help}
          error={errors.get("preset")}
        >
          {(props) => (
            <select
              {...props}
              value={values.preset}
              onChange={(event) => edit({ preset: event.target.value as ProviderPreset }, "preset")}
              className={CONTROL_CLASS}
            >
              {PRESET_ORDER.map((code) => (
                <option key={code} value={code}>
                  {PRESET_INFO.get(code)?.label ?? code}
                </option>
              ))}
            </select>
          )}
        </Field>

        <Field
          id={field("base_url")}
          label="Adresse (base_url)"
          description="http:// ou https://, sans identifiant. Vide : valeur de l'environnement, sinon valeur par défaut du preset."
          error={errors.get("base_url")}
        >
          {(props) => (
            <input
              {...props}
              type="text"
              inputMode="url"
              autoComplete="off"
              spellCheck={false}
              maxLength={PROVIDER_LIMITS.baseUrl + 100}
              value={values.base_url}
              onChange={(event) => edit({ base_url: event.target.value }, "base_url")}
              className={CONTROL_CLASS}
            />
          )}
        </Field>

        <Field
          id={field("model")}
          label="Modèle"
          description="Identifiant du modèle tel que le fournisseur le nomme. Vide : valeur de l'environnement."
          error={errors.get("model")}
        >
          {(props) => (
            <input
              {...props}
              type="text"
              autoComplete="off"
              spellCheck={false}
              value={values.model}
              onChange={(event) => edit({ model: event.target.value }, "model")}
              className={CONTROL_CLASS}
            />
          )}
        </Field>

        {kind === "tts" ? (
          <Field
            id={field("voice")}
            label="Voix"
            description="Identifiant de la voix (propre au modèle). Vide : voix par défaut de la langue de l'agent."
            error={errors.get("voice")}
          >
            {(props) => (
              <input
                {...props}
                type="text"
                autoComplete="off"
                spellCheck={false}
                value={values.voice}
                onChange={(event) => edit({ voice: event.target.value }, "voice")}
                className={CONTROL_CLASS}
              />
            )}
          </Field>
        ) : null}

        <div className="flex flex-wrap items-center gap-3">
          <Button type="submit" variant="primary" inactive={saving}>
            {saving ? "Enregistrement…" : "Enregistrer"}
            <span className="sr-only"> : {KIND_SHORT.get(kind)}</span>
          </Button>
          <Button inactive={!dirty || saving} onClick={reset}>
            Annuler<span className="sr-only"> les modifications : {KIND_SHORT.get(kind)}</span>
          </Button>
          {dirty ? <span className="text-sm text-muted">Modifications non enregistrées.</span> : null}
        </div>
        <ActionStatus status={saveStatus} alert={formError} />
      </form>

      <div className="space-y-2 border-t border-border pt-4">
        <h3 className="font-medium">Valeurs utilisées par l&apos;agent</h3>
        <p className="text-sm text-muted">
          Résultat de la résolution côté serveur (base de données, sinon environnement, sinon
          valeurs du preset). Lecture seule.
        </p>
        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
          <dt className="text-muted">Adresse</dt>
          <dd className="break-all">{view.effective.base_url ?? "Non définie"}</dd>
          <dt className="text-muted">Modèle</dt>
          <dd className="break-all">{view.effective.model ?? "Non défini"}</dd>
          {kind === "tts" ? (
            <>
              <dt className="text-muted">Voix</dt>
              <dd className="break-all">{view.effective.voice ?? "Non définie"}</dd>
            </>
          ) : null}
        </dl>
      </div>

      <div className="space-y-2 border-t border-border pt-4">
        <h3 className="font-medium">Clé d&apos;API</h3>
        <p>
          {view.key_present ? (
            <Badge tone="ok">Clé présente</Badge>
          ) : (
            <Badge tone="warn">Clé absente</Badge>
          )}
        </p>
        <p className="text-sm text-muted">
          La clé se définit dans la variable <code className="font-mono text-foreground">{keyVar}</code>{" "}
          de l&apos;environnement du serveur, puis en redémarrant l&apos;API et l&apos;agent. Elle
          n&apos;est jamais saisie, affichée ni enregistrée ici. Un endpoint local n&apos;en exige pas.
        </p>
      </div>

      <div className="space-y-3 border-t border-border pt-4">
        <h3 className="font-medium">Test de connexion</h3>
        <p className="text-sm text-muted">
          Envoie une vraie requête au fournisseur avec la configuration enregistrée
          {dirty ? " (pas vos modifications en cours : enregistrez d'abord)" : ""}.
        </p>
        <div className="flex flex-wrap items-center gap-3">
          <Button inactive={testing} onClick={() => void runTest()}>
            {testing ? "Test en cours…" : "Tester"}
            <span className="sr-only"> : {KIND_SHORT.get(kind)}</span>
          </Button>
        </div>
        <ActionStatus status={testStatus} alert={testAlert} />
        <LastTest kind={kind} result={view.last_test} />
      </div>
    </section>
  );
}

function LastTest({ kind, result }: Readonly<{ kind: ProviderKind; result: ProviderTestResult | null }>) {
  if (!result) return <p className="text-sm text-muted">Aucun test enregistré.</p>;
  const when = formatDateTime(result.at);
  const latency = formatMs(result.latency_ms);
  const firstByte = formatMs(result.first_byte_ms);
  const firstLabel = FIRST_BYTE_LABELS.get(kind);
  const error = safeText(result.error);
  const detail = safeText(result.detail);
  return (
    <div className="space-y-1 text-sm">
      <p className="font-medium">
        Dernier test : {result.ok ? <Badge tone="ok">Succès</Badge> : <Badge tone="ko">Échec</Badge>}
        {when ? (
          <>
            {" "}
            <time dateTime={result.at ?? undefined} className="font-normal text-muted">
              ({when})
            </time>
          </>
        ) : null}
      </p>
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
        {latency ? (
          <>
            <dt className="text-muted">Durée totale</dt>
            <dd>{latency}</dd>
          </>
        ) : null}
        {firstByte && firstLabel ? (
          <>
            <dt className="text-muted">{firstLabel}</dt>
            <dd>{firstByte}</dd>
          </>
        ) : null}
        {error ? (
          <>
            <dt className="text-muted">Erreur</dt>
            <dd className="min-w-0 [overflow-wrap:anywhere]">{error}</dd>
          </>
        ) : null}
        {detail ? (
          <>
            <dt className="text-muted">Information</dt>
            <dd className="min-w-0 [overflow-wrap:anywhere]">{detail}</dd>
          </>
        ) : null}
      </dl>
    </div>
  );
}
