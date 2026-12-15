import { useCallback, useEffect, useState } from "react";
import { api } from "./api";
import { useSessionStream } from "./hooks";
import type { Defaults, Evidence, Me, Scenario, Session, TamperResult } from "./types";
import RuntimeBanner from "./components/RuntimeBanner";
import LoginPanel from "./components/LoginPanel";
import DemoButtons from "./components/DemoButtons";
import SessionList from "./components/SessionList";
import SessionDetail from "./components/SessionDetail";
import EvidenceViewer from "./components/EvidenceViewer";

const TERMINAL = ["KILLED", "COMPLETED", "INFERENCE_FAILED", "FAILED", "AGENT_STUCK", "BUDGET_EXCEEDED"];
const LEVEL_STATUS: Record<string, string> = {
  ALERT: "ALERT",
  RECOMMEND: "RECOMMEND",
  THROTTLE: "THROTTLED",
  PAUSE: "PAUSED",
  KILL: "KILLED",
  RESUME: "RUNNING",
};

export default function App() {
  const [defaults, setDefaults] = useState<Defaults | null>(null);
  const [me, setMe] = useState<Me | null>(null);
  const [scenarios, setScenarios] = useState<Scenario[]>([]);
  const [sessions, setSessions] = useState<Session[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [session, setSession] = useState<Session | null>(null);
  const [evidence, setEvidence] = useState<Evidence | null>(null);
  const [tamper, setTamper] = useState<TamperResult | null>(null);
  const [lastExec, setLastExec] = useState<Record<string, unknown> | null>(null);
  const [lastInference, setLastInference] = useState<Record<string, unknown> | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const refreshSessions = useCallback(() => {
    api.listSessions().then(setSessions).catch(() => undefined);
  }, []);

  const refreshSelected = useCallback((id: string) => {
    api.getSession(id).then(setSession).catch(() => undefined);
    api.evidence(id).then(setEvidence).catch(() => undefined);
  }, []);

  useEffect(() => {
    api.defaults().then(setDefaults).catch((e) => setError(String(e.message ?? e)));
    api.me().then(setMe).catch(() => undefined);
    api.scenarios().then(setScenarios).catch(() => undefined);
    refreshSessions();
    const timer = setInterval(refreshSessions, 3000);
    return () => clearInterval(timer);
  }, [refreshSessions]);

  useEffect(() => {
    if (!selectedId) return;
    refreshSelected(selectedId);
    const timer = setInterval(() => refreshSelected(selectedId), 3000);
    return () => clearInterval(timer);
  }, [selectedId, refreshSelected]);

  const select = useCallback(
    (id: string) => {
      setSelectedId(id);
      setTamper(null);
      setLastExec(null);
      setLastInference(null);
      refreshSelected(id);
    },
    [refreshSelected]
  );

  useSessionStream(selectedId, (event, data) => {
    if (event === "state") {
      if (typeof data.id === "string") {
        setSession(data as unknown as Session);
      } else {
        setSession((prev) =>
          prev
            ? {
                ...prev,
                status: (data.status as string) ?? prev.status,
                clean: (data.clean as boolean | null) ?? prev.clean,
                error: (data.error as string | null) ?? prev.error,
              }
            : prev
        );
        if (TERMINAL.includes(data.status as string) && selectedId) {
          refreshSelected(selectedId);
        }
      }
    } else if (event === "usage") {
      setSession((prev) =>
        prev
          ? {
              ...prev,
              governor: {
                ...prev.governor,
                ratios: (data.ratios as Record<string, number>) ?? prev.governor.ratios,
                max_ratio: (data.max_ratio as number) ?? prev.governor.max_ratio,
              },
            }
          : prev
      );
    } else if (event === "intervention") {
      setSession((prev) => {
        if (!prev) return prev;
        const iv = data as unknown as import("./types").Intervention;
        const existing = prev.governor.interventions;
        if (existing.some((e) => e.ts === iv.ts && e.level === iv.level)) return prev;
        return {
          ...prev,
          status: LEVEL_STATUS[iv.level] ?? prev.status,
          governor: { ...prev.governor, interventions: [...existing, iv] },
        };
      });
    } else if (event === "exec") {
      setLastExec(data);
    } else if (event === "inference") {
      setLastInference(data);
    } else if (event === "terminated") {
      if (selectedId) refreshSelected(selectedId);
    } else if (event === "governor_error") {
      setError(`governor: ${JSON.stringify(data)}`);
    }
  });

  const runScenario = async (s: Scenario) => {
    setBusy(true);
    setError(null);
    try {
      const created = await api.createSession({
        mode: s.mode,
        code: s.code,
        task: s.task,
        budgets: s.budgets,
        scenario: s.id,
      });
      refreshSessions();
      select(created.id);
    } catch (e) {
      setError(String((e as Error).message ?? e));
    } finally {
      setBusy(false);
    }
  };

  const control = async (action: "pause" | "resume" | "kill") => {
    if (!selectedId) return;
    setError(null);
    try {
      const updated = await api[action](selectedId);
      setSession(updated);
      refreshSessions();
    } catch (e) {
      setError(String((e as Error).message ?? e));
    }
  };

  const isOperator = me?.role === "operator";

  return (
    <div className="app">
      <header>
        <h1>
          Agent<span className="accent">Limit</span>
        </h1>
        <LoginPanel
          me={me}
          onLogin={async (token) => {
            await api.login(token);
            setMe(await api.me());
          }}
          onLogout={async () => {
            await api.logout();
            setMe(await api.me());
          }}
        />
      </header>
      <RuntimeBanner defaults={defaults} />
      {error && <div className="global-error">{error}</div>}
      <DemoButtons scenarios={scenarios} busy={busy} onRun={runScenario} />
      <main>
        <aside>
          <SessionList sessions={sessions} selectedId={selectedId} onSelect={select} />
        </aside>
        <section className="content">
          {session ? (
            <SessionDetail
              session={session}
              isOperator={isOperator}
              lastExec={lastExec}
              lastInference={lastInference}
              onPause={() => control("pause")}
              onResume={() => control("resume")}
              onKill={() => control("kill")}
            />
          ) : (
            <p className="muted">Select a session or run a demo scenario.</p>
          )}
          <EvidenceViewer
            evidence={evidence}
            tamper={tamper}
            isOperator={isOperator}
            onTamper={async () => {
              try {
                setTamper(await api.tamperDemo());
                if (selectedId) setEvidence(await api.evidence(selectedId));
              } catch (e) {
                setError(String((e as Error).message ?? e));
              }
            }}
          />
        </section>
      </main>
      <footer className="muted">
        Defaults (SSOT): cpu {defaults?.budgets.cpu_seconds ?? "…"}s · memory{" "}
        {defaults?.budgets.memory_mb ?? "…"}MB · tokens {defaults?.budgets.tokens ?? "…"} ·
        wall {defaults?.budgets.wall_seconds ?? "…"}s · ${defaults?.budgets.dollars ?? "…"} ·
        sample {defaults?.governor_sample_ms ?? "…"}ms
      </footer>
    </div>
  );
}
