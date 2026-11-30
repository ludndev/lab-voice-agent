"use client";

import { Badge, Notice, ResourceView } from "@/components/ui/feedback";
import {
  SLACK_DOCS,
  SLACK_STEPS,
  SLACK_VARIABLES,
  channelLabel,
  channelState,
} from "@/lib/channels";
import { safeText } from "@/lib/format";
import { useResource } from "@/lib/hooks";
import { callApi } from "@/lib/request";

const loadStatus = (signal: AbortSignal) => callApi((client) => client.GET("/v1/status", { signal }));
const loadSettings = (signal: AbortSignal) =>
  callApi((client) => client.GET("/v1/settings", { signal }));

export function ChannelsPage() {
  const status = useResource(loadStatus);
  const settings = useResource(loadSettings);
  return (
    <>
      <h1 className="text-2xl font-semibold">Canaux</h1>
      <p className="mt-2 max-w-prose text-muted">
        Connexion de chaque canal par lequel on peut appeler l&apos;agent. Cette page est en lecture
        seule : la configuration des canaux passe par l&apos;environnement du serveur.
      </p>

      <div className="mt-6 grid max-w-3xl grid-cols-[minmax(0,1fr)] gap-8">
        <section aria-labelledby="channels-state" className="space-y-3">
          <h2 id="channels-state" className="text-lg font-semibold">
            État de la connexion
          </h2>
          <ResourceView state={status.state} reload={status.reload} what="l'état des canaux">
            {(data) =>
              data.channels.length === 0 ? (
                <Notice tone="info">
                  Aucun canal n&apos;est actif : Slack n&apos;est pas configuré ou n&apos;a pas démarré.
                  Suivez les étapes d&apos;installation ci-dessous.
                </Notice>
              ) : (
                <ul className="grid gap-3">
                  {data.channels.map((channel) => {
                    const state = channelState(channel.connected);
                    const detail = safeText(channel.detail, 120);
                    return (
                      <li
                        key={channel.name}
                        className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-lg border border-border px-4 py-3"
                      >
                        <span className="font-medium">{channelLabel(channel.name)}</span>
                        <Badge tone={state.tone}>{state.label}</Badge>
                        {detail ? <span className="min-w-0 text-sm text-muted [overflow-wrap:anywhere]">{detail}</span> : null}
                      </li>
                    );
                  })}
                </ul>
              )
            }
          </ResourceView>
        </section>

        <section aria-labelledby="channels-allowlist" className="space-y-3">
          <h2 id="channels-allowlist" className="text-lg font-semibold">
            Slack : configuration du serveur
          </h2>
          <ResourceView state={settings.state} reload={settings.reload} what="les paramètres">
            {(data) => (
              <div className="space-y-6">
                <div className="space-y-2">
                  <h3 className="font-medium">Variables d&apos;environnement</h3>
                  <p className="text-sm text-muted">
                    Seule la présence est indiquée : les valeurs ne sont jamais affichées.
                  </p>
                  <ul className="grid gap-2">
                    {SLACK_VARIABLES.map((variable) => (
                      <li key={variable.env} className="flex flex-wrap items-center gap-x-3 gap-y-1">
                        <code className="font-mono">{variable.env}</code>
                        {data.slack[variable.key] ? (
                          <Badge tone="ok">Définie</Badge>
                        ) : (
                          <Badge tone="warn">Absente</Badge>
                        )}
                        <span className="text-sm text-muted">{variable.role}</span>
                      </li>
                    ))}
                  </ul>
                </div>

                <div className="space-y-2">
                  <h3 className="font-medium">
                    Personnes autorisées (<code className="font-mono">SLACK_ALLOWED_USER_IDS</code>)
                  </h3>
                  {data.channel_allowlist.length === 0 ? (
                    <p className="text-sm">
                      <Badge tone="warn">Liste vide</Badge> Personne n&apos;est autorisé à appeler
                      l&apos;agent depuis Slack tant que la liste est vide.
                    </p>
                  ) : (
                    <ul className="flex flex-wrap gap-2" aria-label="Identifiants Slack autorisés">
                      {data.channel_allowlist.map((id) => (
                        <li key={id}>
                          <code className="rounded-md border border-border bg-surface px-2 py-1 font-mono text-sm">
                            {safeText(id, 40)}
                          </code>
                        </li>
                      ))}
                    </ul>
                  )}
                  <p className="text-sm text-muted">
                    Lecture seule : la liste se modifie dans l&apos;environnement du serveur (identifiants
                    séparés par des virgules), puis en redémarrant l&apos;API.
                  </p>
                </div>
              </div>
            )}
          </ResourceView>
        </section>

        <section aria-labelledby="channels-install" className="space-y-3">
          <h2 id="channels-install" className="text-lg font-semibold">
            Installer Slack
          </h2>
          <ol className="list-decimal space-y-2 break-words pl-6">
            {SLACK_STEPS.map((step) => (
              <li key={step}>{step}</li>
            ))}
          </ol>
          <p className="text-sm text-muted">Pour aller plus loin, dans le dépôt :</p>
          <ul className="list-disc pl-6 text-sm">
            {SLACK_DOCS.map((path) => (
              <li key={path}>
                <code className="break-all font-mono">{path}</code>
              </li>
            ))}
          </ul>
        </section>
      </div>
    </>
  );
}
