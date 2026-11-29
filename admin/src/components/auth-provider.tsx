"use client";

import { createContext, useContext, useEffect, useState, useSyncExternalStore } from "react";
import {
  type AuthController,
  type AuthState,
  type LoginResult,
  createAuthController,
} from "@/lib/auth";

export interface AuthValue {
  status: AuthState["status"];
  notice: string | undefined;
  warning: string | undefined;
  focus: AuthState["focus"];
  login: (key: string) => Promise<LoginResult>;
  logout: () => void;
}

const AuthContext = createContext<AuthController | null>(null);
const SERVER_STATE: AuthState = { status: "loading" };

export function AuthProvider({ children }: Readonly<{ children: React.ReactNode }>) {
  const [controller] = useState(() => createAuthController());
  useEffect(() => {
    controller.init();
    return () => controller.dispose();
  }, [controller]);
  return <AuthContext.Provider value={controller}>{children}</AuthContext.Provider>;
}

/** `{ status: "loading" | "anonymous" | "authenticated", login, logout }`. */
export function useAuth(): AuthValue {
  const controller = useContext(AuthContext);
  if (!controller) throw new Error("useAuth must be used inside <AuthProvider>");
  const state = useSyncExternalStore(controller.subscribe, controller.getState, () => SERVER_STATE);
  return {
    status: state.status,
    notice: state.notice,
    warning: state.warning,
    focus: state.focus,
    login: controller.login,
    logout: () => controller.logout(),
  };
}
