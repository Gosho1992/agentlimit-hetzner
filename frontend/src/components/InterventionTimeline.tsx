import type { Intervention } from "../types";

function flag(ok: boolean): string {
  return ok ? "✓" : "✗";
}

export default function InterventionTimeline({
  interventions,
}: {
  interventions: Intervention[];
}) {
  return (
    <div className="timeline">
      <h3>Intervention timeline</h3>
      {interventions.length === 0 && <p className="muted">No interventions yet.</p>}
      <ol>
        {interventions.map((iv, i) => (
          <li key={`${iv.ts}-${i}`} className={`timeline-item level-${iv.level.toLowerCase()}`}>
            <span className="timeline-level">{iv.level}</span>
            <span className="timeline-flags">
              requested {flag(iv.requested)} · applied {flag(iv.applied)} · verified{" "}
              {flag(iv.verified)}
            </span>
            <span className="timeline-reason">{iv.reason}</span>
            <span className="timeline-detail muted">{iv.detail}</span>
          </li>
        ))}
      </ol>
    </div>
  );
}
