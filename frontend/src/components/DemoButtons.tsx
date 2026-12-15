import type { Scenario } from "../types";

interface Props {
  scenarios: Scenario[];
  busy: boolean;
  onRun: (scenario: Scenario) => void;
}

export default function DemoButtons({ scenarios, busy, onRun }: Props) {
  return (
    <div className="demos">
      <h2>Demo scenarios</h2>
      <div className="demo-grid">
        {scenarios.map((s) => (
          <button
            key={s.id}
            className="demo-card"
            disabled={busy}
            onClick={() => onRun(s)}
            title={s.description}
          >
            <span className="demo-label">{s.label}</span>
            <span className="demo-meta">
              {s.mode} mode{s.requires_llm ? " · requires LLM" : " · no LLM needed"}
            </span>
            <span className="demo-desc">{s.description}</span>
          </button>
        ))}
      </div>
    </div>
  );
}
