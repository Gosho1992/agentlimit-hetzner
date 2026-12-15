import type { Defaults, Evidence, Me, Scenario, Session, TamperResult } from "./types";

async function json<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(path, {
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    ...init,
  });
  if (!resp.ok) {
    let detail = `${resp.status} ${resp.statusText}`;
    try {
      const body = await resp.json();
      if (body.detail) detail = body.detail;
    } catch {
      /* non-JSON error body */
    }
    throw new Error(detail);
  }
  return (await resp.json()) as T;
}

export const api = {
  defaults: () => json<Defaults>("/api/defaults"),
  scenarios: () => json<Scenario[]>("/api/scenarios"),
  me: () => json<Me>("/api/auth/me"),
  login: (token: string) =>
    json<{ role: string }>("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ token }),
    }),
  logout: () => json<{ role: string }>("/api/auth/logout", { method: "POST" }),
  listSessions: () => json<Session[]>("/api/sessions"),
  getSession: (id: string) => json<Session>(`/api/sessions/${id}`),
  createSession: (body: {
    mode: string;
    code?: string;
    task?: string;
    budgets?: Record<string, number>;
    scenario?: string;
  }) =>
    json<Session>("/api/sessions", { method: "POST", body: JSON.stringify(body) }),
  pause: (id: string) => json<Session>(`/api/sessions/${id}/pause`, { method: "POST" }),
  resume: (id: string) => json<Session>(`/api/sessions/${id}/resume`, { method: "POST" }),
  kill: (id: string, reason = "operator kill") =>
    json<Session>(`/api/sessions/${id}/kill`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),
  evidence: (id: string) => json<Evidence>(`/api/sessions/${id}/evidence`),
  tamperDemo: () =>
    json<TamperResult>("/api/evidence/tamper-demo", { method: "POST" }),
};
