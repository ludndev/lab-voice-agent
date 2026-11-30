"use client";

import Link from "next/link";
import { Badge, CopyButton, ResourceView } from "@/components/ui/feedback";
import { formatDuration, retentionText, safeText } from "@/lib/format";
import { useResource } from "@/lib/hooks";
import { callApi } from "@/lib/request";

const loadSettings = (signal: AbortSignal) =>
  callApi((client) => client.GET("/v1/settings", { signal }));
const loadStatus = (signal: AbortSignal) => callApi((client) => client.GET("/v1/status", { signal }));

function Row({
  label,
  children,
}: Readonly<{ label: string; children: React.ReactNode }>) {
  return (
    <div className="grid gap-1 border-b border-border py-3 sm:grid-cols-[14rem_1fr] sm:gap-4">
      <dt className="font-medium">{label}</dt>
      <dd className="min-w-0 space-y-1">{children}</dd>
    </div>
  );
}

function CopyRow({ label, value, what }: Readonly<{ label: string; value: string; what: string }>) {
  const text = safeText(value, 500);
  return (
    <Row label={label}>
      {text ? (
        <>
          <p className="break-all font-mono text-sm">{text}</p>
          <CopyButton value={text} what={what} />
        </>
      ) : (
        <p className="text-muted">Non définie</p>
      )}
    </Row>
  );
}

export function SettingsPage() {
  const settings = useResource(loadSettings);
  const status = useResource(loadStatus);
  return (
    <>
      <h1 className="text-2xl font-semibold">Paramètres</h1>
      <p className="mt-2 max-w-prose text-muted">
        Configuration publique du serveur, en lecture seule : ces valeurs viennent de
        l&apos;environnement et se modifient là, puis en redémarrant l&apos;API.
      </p>

      <div className="mt-6 max-w-3xl space-y-8">
        <section aria-labelledby="settings-values">
          <h2 id="settings-values" className="text-lg font-semibold">
            Configuration
          </h2>
          <ResourceView state={settings.state} reload={settings.reload} what="les paramètres">
            {(data) => (
              <dl className="mt-2 border-t border-border">
                <CopyRow
                  label="URL publique"
                  value={data.public_base_url}
                  what="L'URL publique"
                />
                <CopyRow
                  label="URL publique de LiveKit"
                  value={data.livekit_public_url}
                  what="L'URL de LiveKit"
                />
                <Row label="Rétention des transcriptions">
                  <p>{retentionText(data.transcript_retention_days)}</p>
                  <p className="text-sm text-muted">
                    Nombre de jours pendant lesquels les transcriptions sont gardées (variable
                    TRANSCRIPT_RETENTION_DAYS). 0 signifie aucune suppression automatique.
                  </p>
                </Row>
                <Row label="Version">
                  <p className="font-mono">{safeText(data.app_version, 60)}</p>
                </Row>
                <Row label="Environnement">
                  <p>
                    <Badge tone="neutral">{safeText(data.app_env, 30)}</Badge>
                  </p>
                </Row>
              </dl>
            )}
          </ResourceView>
        </section>

        <section aria-labelledby="settings-status" className="space-y-3">
          <h2 id="settings-status" className="text-lg font-semibold">
            État du système
          </h2>
          <ResourceView state={status.state} reload={status.reload} what="l'état du système">
            {(data) => (
              <ul className="grid gap-2">
                <li className="flex flex-wrap items-center gap-3">
                  <span className="font-medium">Base de données</span>
                  {data.api.database_ok ? <Badge tone="ok">Opérationnelle</Badge> : <Badge tone="ko">En panne</Badge>}
                </li>
                <li className="flex flex-wrap items-center gap-3">
                  <span className="font-medium">LiveKit</span>
                  {data.livekit.reachable ? <Badge tone="ok">Joignable</Badge> : <Badge tone="ko">Injoignable</Badge>}
                </li>
                <li className="text-sm text-muted">
                  API en marche depuis {formatDuration(data.api.uptime_s)} (version{" "}
                  {safeText(data.api.version, 60)}).
                </li>
              </ul>
            )}
          </ResourceView>
          <p>
            <Link href="/admin/" className="text-accent underline">
              Voir le tableau de bord
            </Link>
          </p>
        </section>
      </div>
    </>
  );
}
