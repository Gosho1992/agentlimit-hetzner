import type { Session } from "../types";
import { statusClass } from "./SessionList";
import InterventionTimeline from "./InterventionTimeline";

const DIMENSIONS: Array<{ key: string; label: string }> = [
  { key: "cpu", label: "CPU" },
  { key: "memory", label: "Memory" },
  { key: "tokens", label: "Tokens" },
  { key: "wall_clock", label: "Wall clock" },
  { key: "dollars", label: "Dollars" },
];

interface Props {
  session: Session;
  isOperator: boolean;
  lastExec: Record<string, unknown> | null;
  lastInference: Record<string, unknown> | null;
  onPause: () => void;
  onResume: () => void;
  onKill: () => void;
}

export default function SessionDetail({
  session,
  isOperator,
  lastExec,
  lastInference,
  onPause,
  onResume,
  onKill,
}: Props) {
  const ratios = session.governor?.ratios ?? {};
  const terminal = ["KILLED", "COMPLETED", "INFERENCE_FAILED", "FAILED", "AGENT_STUCK", "BUDGET_EXCEEDED"].includes(
    session.status
  );
  return (
    <div className="session-detail">
      <div className="detail-header">
        <h2>
          Session <code>{session.id}</code>
        </h2>
        <span className={`status-chip ${statusClass(session.status)}`}>
          {session.status}
        </span>
        {session.clean === true && <span className="clean-chip">clean</span>}
        {session.clean === false && <span className="dirty-chip">not clean</span>}
      </div>
      <p className="muted">
        {session.mode} mode · runtime <code>{session.runtime_class}</code>
        {session.scenario ? ` · scenario ${session.scenario}` : ""}
      </p>
      {session.error && <p className="error-text">{session.error}</p>}

      <div className="ratio-bars">
        {DIMENSIONS.map(({ key, label }) => {
          const ratio = ratios[key] ?? 0;
          const pct = Math.min(100, ratio * 100);
          const level =
            ratio >= 1 ? "kill" : ratio >= 0.95 ? "pause" : ratio >= 0.85 ? "throttle" : ratio >= 0.7 ? "alert" : "ok";
          return (
            <div className="ratio-row" key={key}>
              <span className="ratio-label">{label}</span>
              <div className="ratio-track">
                <div className={`ratio-fill ${level}`} style={{ width: `${pct}%` }} />
              </div>
              <span className="ratio-value">{(ratio * 100).toFixed(1)}%</span>
            </div>
          );
        })}
      </div>
      <p className="muted">
        usage: {session.usage.tokens} tokens · ${session.usage.dollars.toFixed(6)}
      </p>

      {isOperator && !terminal && (
        <div className="controls">
          {session.status !== "PAUSED" && <button onClick={onPause}>Pause</button>}
          {session.status === "PAUSED" && <button onClick={onResume}>Resume</button>}
          <button className="danger" onClick={onKill}>
            Kill
          </button>
        </div>
      )}

      {session.containment && (
        <div className="containment">
          <h3>
            Containment probe{" "}
            <span className={session.containment.all_passed ? "ok-text" : "error-text"}>
              {session.containment.all_passed ? "all passed" : "FAILED"}
            </span>
          </h3>
          <ul>
            {Object.entries(session.containment.checks).map(([name, check]) => (
              <li key={name}>
                <span className={check.passed ? "ok-text" : "error-text"}>
                  {check.passed ? "✓" : "✗"}
                </span>{" "}
                <strong>{name}</strong> <span className="muted">{check.detail}</span>
              </li>
            ))}
          </ul>
        </div>
      )}

      <InterventionTimeline interventions={session.governor?.interventions ?? []} />

      {lastExec && (
        <div className="exec-output">
          <h3>Last exec</h3>
          <pre>{JSON.stringify(lastExec, null, 2)}</pre>
        </div>
      )}
      {lastInference && (
        <div className="exec-output">
          <h3>Last inference</h3>
          <pre>{JSON.stringify(lastInference, null, 2)}</pre>
        </div>
      )}
    </div>
  );
}
