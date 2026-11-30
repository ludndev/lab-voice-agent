"use client";

import { useEffect, useRef } from "react";
import type { Caption } from "@/lib/join/captions";

/** Live captions. Text only (React escapes it); not announced: the audio carries the same words. */
export function CaptionsView({ captions }: { captions: readonly Caption[] }) {
  const box = useRef<HTMLDivElement>(null);
  // Follow the conversation, unless the person scrolled up to read: then stay where they are.
  const pinned = useRef(true);
  useEffect(() => {
    const el = box.current;
    if (el && pinned.current) el.scrollTop = el.scrollHeight;
  }, [captions]);
  const onScroll = () => {
    const el = box.current;
    if (el) pinned.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
  };
  return (
    <div
      ref={box}
      onScroll={onScroll}
      role="log"
      aria-live="off"
      aria-label="Sous-titres de l'appel"
      className="max-h-64 min-h-24 overflow-y-auto rounded-lg border border-border bg-surface p-3 text-base"
    >
      {captions.length === 0 ? (
        <p className="text-muted">Les sous-titres apparaîtront ici.</p>
      ) : (
        <ul className="space-y-2">
          {captions.map((caption) => (
            <li key={`${caption.role}-${caption.id}`} className={caption.final ? "" : "text-muted"}>
              <span className="font-semibold">{caption.role === "user" ? "Vous" : "Assistant"}</span>
              {" : "}
              <span className="break-words">{caption.text}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
