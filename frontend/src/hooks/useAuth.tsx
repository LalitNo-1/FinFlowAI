import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api, ApiError, tokenStore } from "@/services/api";
import type { TokenResponse, User } from "@/types/api";

interface AuthState {
  user: User | null;
  permissions: string[];
  loading: boolean;
  login: (email: string, password: string) => Promise<void>;
  loginWithSsoCode: (code: string) => Promise<void>;
  logout: () => void;
  can: (permission: string) => boolean;
}

const AuthContext = createContext<AuthState | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [permissions, setPermissions] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const qc = useQueryClient();

  useEffect(() => {
    if (!tokenStore.get()) {
      setLoading(false);
      return;
    }
    api.me()
      .then((r) => { setUser(r.user); setPermissions(r.permissions); })
      // Only an authentication failure ends the session; a network blip or 5xx keeps the token for a retry.
      .catch((e) => { if (e instanceof ApiError && e.status === 401) tokenStore.clear(); })
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    // Drop cached data too, so a different user signing in on this tab never sees the previous user's results.
    const onUnauthorized = () => { setUser(null); setPermissions([]); qc.clear(); };
    window.addEventListener("finflow:unauthorized", onUnauthorized);
    return () => window.removeEventListener("finflow:unauthorized", onUnauthorized);
  }, [qc]);

  const start = useCallback((r: TokenResponse) => {
    qc.clear();
    tokenStore.set(r.access_token);
    sessionStorage.removeItem("finflow.sessionExpired");
    setUser(r.user);
    setPermissions(r.permissions);
  }, [qc]);

  const login = useCallback(async (email: string, password: string) => start(await api.login(email, password)), [start]);
  const loginWithSsoCode = useCallback(async (code: string) => start(await api.ssoExchange(code)), [start]);

  const logout = useCallback(() => {
    tokenStore.clear();
    setUser(null);
    setPermissions([]);
    qc.clear();
  }, [qc]);

  const value = useMemo(() => ({ user, permissions, loading, login, loginWithSsoCode, logout, can: (p: string) => permissions.includes(p) }), [user, permissions, loading, login, loginWithSsoCode, logout]);
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthState {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside AuthProvider");
  return ctx;
}
