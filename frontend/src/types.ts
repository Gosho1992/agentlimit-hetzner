export interface Budgets {
  cpu_seconds: number;
  memory_bytes: number;
  tokens: number;
  wall_seconds: number;
  dollars: number;
}

export interface Usage {
  tokens: number;
  dollars: number;
}

export interface Intervention {
  level: string;
  reason: string;
  ratios: Record<string, number>;
  requested: boolean;
  applied: boolean;
  verified: boolean;
  detail: string;
  ts: number;
}

export interface GovernorSnapshot {
  status: string;
  level: string;
  ratios: Record<string, number>;
  max_ratio: number;
  error_streak: number;
  finished: boolean;
  interventions: Intervention[];
}

export interface ContainmentCheck {
  passed: boolean;
  detail: string;
}

export interface Session {
  id: string;
  mode: string;
  role: string;
  status: string;
  created_at: string;
  scenario: string;
  task: string;
  budgets: Budgets;
  usage: Usage;
  runtime_class: string;
  clean: boolean | null;
  error: string | null;
  containment: { checks: Record<string, ContainmentCheck>; all_passed: boolean } | null;
  governor: GovernorSnapshot;
}

export interface Defaults {
  deployment_profile: string;
  runtime_class: string;
  runtime_label: string;
  budgets: {
    cpu_seconds: number;
    memory_mb: number;
    tokens: number;
    wall_seconds: number;
    dollars: number;
  };
  ladder: Record<string, number>;
  governor_sample_ms: number;
  pause_grace_seconds: number;
  caps: Record<string, number>;
  guest_caps: Record<string, number>;
}

export interface Scenario {
  id: string;
  label: string;
  mode: string;
  requires_llm: boolean;
  description: string;
  code?: string;
  task?: string;
  budgets?: Record<string, number>;
}

export interface EvidenceRecord {
  seq: number;
  session_id: string;
  ts: string;
  event_type: string;
  payload: Record<string, unknown>;
  runtime_class: string;
  prev_hash: string;
  hash: string;
  signature: string;
}

export interface Evidence {
  session_id: string;
  runtime_class: string;
  runtime_label: string;
  pubkey: string;
  records: EvidenceRecord[];
  verification: { ok: boolean; summary: string; errors: string[] };
}

export interface TamperResult {
  session_id: string;
  tampered: boolean;
  detected: boolean;
  detection: string;
  original_intact: boolean;
  note: string;
}

export interface Me {
  role: "operator" | "guest";
  caps: Record<string, number>;
  guest_mode: boolean;
}
