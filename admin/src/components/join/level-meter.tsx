"use client";

import { useEffect, useRef } from "react";
import type { JoinController } from "@/lib/join/controller";

/** Microphone level bar. Writes to the DOM directly: no React render per frame. */
export function LevelMeter({ controller, muted }: { controller: JoinController; muted: boolean }) {
  const bar = useRef<HTMLDivElement>(null);
  useEffect(() => {
    return controller.subscribeLevel((level) => {
      if (bar.current) bar.current.style.transform = `scaleX(${level.toFixed(3)})`;
    });
  }, [controller]);
  return (
    <div
      className="h-3 w-full overflow-hidden rounded-full border border-field bg-surface"
      aria-hidden="true"
      data-muted={muted}
    >
      <div ref={bar} data-testid="level-bar" className="h-full origin-left bg-accent" style={{ transform: "scaleX(0)" }} />
    </div>
  );
}
