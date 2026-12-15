import type { Evidence, TamperResult } from "../types";

interface Props {
  evidence: Evidence | null;
  tamper: TamperResult | null;
  isOperator: boolean;
  onTamper: () => void;
}

export default function EvidenceViewer({ evidence, tamper, isOperator, onTamper }: Props) {
  if (!evidence) {
    return (
      <div className="evidence">
        <h2>Evidence</h2>
        <p className="muted">Select a session to inspect its evidence ledger.</p>
      </div>
    );
  }
  return (
    <div className="evidence">
      <h2>Evidence ledger</h2>
      <p className="muted">
        runtime_class <code>{evidence.runtime_class}</code> ·{" "}
        <span className={evidence.verification.ok ? "ok-text" : "error-text"}>
          {evidence.verification.summary}
        </span>
      </p>
      <p className="muted pubkey">
        Ed25519 pubkey: <code>{evidence.pubkey}</code>
      </p>
      {isOperator && (
        <button onClick={onTamper} className="tamper-btn">
          Run tamper demo (scratch copy)
        </button>
      )}
      {tamper && (
        <div className={tamper.detected ? "tamper-result detected" : "tamper-result"}>
          <strong>{tamper.detected ? "Tamper detected" : "Tamper NOT detected"}</strong>
          <p>{tamper.detection}</p>
          <p className="muted">
            original intact: {String(tamper.original_intact)} — {tamper.note}
          </p>
        </div>
      )}
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>seq</th>
              <th>ts</th>
              <th>event</th>
              <th>hash</th>
              <th>signature</th>
            </tr>
          </thead>
          <tbody>
            {evidence.records.map((r) => (
              <tr key={r.seq}>
                <td>{r.seq}</td>
                <td className="muted">{r.ts}</td>
                <td>{r.event_type}</td>
                <td className="hash" title={r.hash}>
                  {r.hash.slice(0, 12)}…
                </td>
                <td className="hash" title={r.signature}>
                  {r.signature.slice(0, 12)}…
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
