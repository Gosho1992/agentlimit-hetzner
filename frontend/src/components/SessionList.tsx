import type { Session } from "../types";

export function statusClass(status: string): string {
  return `status-${status.toLowerCase()}`;
}

interface Props {
  sessions: Session[];
  selectedId: string | null;
  onSelect: (id: string) => void;
}

export default function SessionList({ sessions, selectedId, onSelect }: Props) {
  return (
    <div className="session-list">
      <h2>Sessions</h2>
      {sessions.length === 0 && <p className="muted">No sessions yet. Run a demo.</p>}
      <ul>
        {sessions.map((s) => (
          <li
            key={s.id}
            className={s.id === selectedId ? "selected" : ""}
            onClick={() => onSelect(s.id)}
          >
            <span className={`status-chip ${statusClass(s.status)}`}>{s.status}</span>
            <span className="session-id">{s.id}</span>
            <span className="session-meta">
              {s.scenario || s.mode} · {s.mode}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}
