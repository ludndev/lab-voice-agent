"use client";

import { useEffect, useState, useSyncExternalStore } from "react";
import { createBrowserDeps } from "@/lib/join/browser-deps";
import { JoinController, type JoinState } from "@/lib/join/controller";
import { loadLivekit } from "@/lib/join/livekit-session";
import { captureJoinParams, cleanAddressBar } from "@/lib/join/params";

export function useJoin(): { state: JoinState; controller: JoinController } {
  const [controller] = useState(() => new JoinController(createBrowserDeps()));
  const state = useSyncExternalStore(controller.subscribe, controller.getState, controller.getState);

  useEffect(() => {
    // Read the link, keep the key in memory and clean the address bar right away.
    const params = captureJoinParams(window.location);
    cleanAddressBar(window.location, window.history);
    controller.init(params);
    if (params) void loadLivekit().catch(() => undefined); // warm up the SDK chunk: no key involved
    return () => controller.dispose();
  }, [controller]);

  return { state, controller };
}
