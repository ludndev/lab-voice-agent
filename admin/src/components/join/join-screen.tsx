"use client";

import { useEffect, useRef } from "react";
import { CaptionsView } from "@/components/join/captions-view";
import { LevelMeter } from "@/components/join/level-meter";
import { formatDuration, statusLine } from "@/lib/join/format";
import { useJoin } from "@/lib/join/use-join";

const BUTTON =
  "inline-flex min-h-12 w-full items-center justify-center rounded-lg px-5 py-3 text-base font-semibold disabled:cursor-not-allowed disabled:opacity-60";
const PRIMARY = `${BUTTON} bg-accent text-on-accent`;
const SECONDARY = `${BUTTON} border border-field bg-surface text-foreground`;
const DANGER = `${BUTTON} border border-danger text-danger`;

export function JoinScreen() {
  const { state, controller } = useJoin();
  const heading = useRef<HTMLHeadingElement>(null);
  const previous = useRef(state.phase);

  // Move the focus to the new heading when the screen changes (never on the first render).
  useEffect(() => {
    if (previous.current !== state.phase && state.phase !== "ready") heading.current?.focus();
    previous.current = state.phase;
  }, [state.phase]);

  const { phase } = state;
  const busy = phase === "requesting-mic" || phase === "exchanging" || phase === "connecting";
  const status = statusLine(phase, state.agentPresent, state.reconnecting);

  let title = "Rejoindre l'appel";
  if (phase === "ended") title = "Appel terminé";
  else if (phase === "error") title = state.durationS === undefined ? "Impossible de rejoindre l'appel" : "Appel interrompu";
  else if (phase === "connected") title = "Appel en cours";

  return (
    <main className="mx-auto flex min-h-screen w-full max-w-md flex-col gap-5 px-4 py-8">
      <h1 ref={heading} tabIndex={-1} className="text-2xl font-semibold outline-none">
        {title}
      </h1>

      {phase === "idle" && <p className="text-muted">Chargement…</p>}

      {phase === "ready" && (
        <>
          <p>
            Touchez « Rejoindre » pour parler à l&apos;assistant. Le navigateur vous demandera l&apos;accès au
            microphone. Ce lien ne peut servir qu&apos;une seule fois.
          </p>
          <button type="button" className={PRIMARY} onClick={() => void controller.start()}>
            Rejoindre
          </button>
        </>
      )}

      {/* One polite status line for progress and connection changes; errors use their own alert. */}
      <p role="status" className="min-h-6 text-muted">
        {status}
      </p>

      {busy && (
        <button type="button" className={SECONDARY} onClick={() => controller.cancel()}>
          Annuler
        </button>
      )}

      {phase === "connected" && (
        <>
          {state.audioBlocked && (
            <button type="button" className={SECONDARY} onClick={() => void controller.enableAudio()}>
              Activer le son
            </button>
          )}
          <div className="space-y-2">
            <p className="text-sm text-muted">{state.muted ? "Micro coupé" : "Niveau du micro"}</p>
            <LevelMeter controller={controller} muted={state.muted} />
          </div>
          <div className="grid grid-cols-2 gap-3">
            <button type="button" className={SECONDARY} onClick={() => void controller.toggleMute()}>
              {state.muted ? "Réactiver le micro" : "Couper le micro"}
            </button>
            <button type="button" className={DANGER} onClick={() => void controller.hangUp()}>
              Raccrocher
            </button>
          </div>
        </>
      )}

      {(phase === "connected" || state.captions.length > 0) && <CaptionsView captions={state.captions} />}

      {phase === "error" && state.failure && (
        <>
          <p role="alert" className="rounded-lg border border-danger p-3 text-danger">
            {state.failure.message}
          </p>
          {state.failure.retryable && (
            <button type="button" className={PRIMARY} onClick={() => void controller.start()}>
              Réessayer
            </button>
          )}
        </>
      )}

      {phase === "ended" && state.end && (
        <div className="space-y-2">
          <p>{state.end.message}</p>
          {state.durationS !== undefined && <p className="text-muted">Durée : {formatDuration(state.durationS)}</p>}
          <p className="text-muted">Vous pouvez fermer cette page. Pour un nouvel appel, demandez-en un.</p>
        </div>
      )}
    </main>
  );
}
