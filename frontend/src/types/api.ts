// Types mirror backend/app/schemas/api.py — keep in sync.
export type Role = "ADMIN" | "SUPERVISOR" | "ANALYST" | "AUDITOR";
export type CaseStatus = "RECEIVED" | "VALIDATED" | "PLANNED" | "AWAITING_APPROVAL" | "EXECUTING" | "VERIFIED" | "ESCALATED";
export type Disposition = "CONFIRMED_SUSPICIOUS" | "FALSE_POSITIVE" | "NEEDS_FURTHER_INVESTIGATION" | "ESCALATED";
export type RiskLevel = "LOW" | "MEDIUM" | "HIGH" | "CRITICAL";

export interface Page<T> { items: T[]; total: number; page: number; page_size: number }

export interface User { id: string; email: string; full_name: string; role: Role; is_active: boolean }
export interface SignupRequest { id: string; email: string; full_name: string; created_at: string }
export interface TokenResponse { access_token: string; token_type: string; expires_in: number; user: User; permissions: string[] }
export interface MeResponse { user: User; permissions: string[] }

export interface Alert {
  id: string; alert_ref: string; event_id: string; source: string; schema_version: string; transaction_ref: string;
  account_token: string; rule_code: string; rule_description: string | null; severity: RiskLevel; risk_signals: string[];
  occurred_at: string; received_at: string; correlation_id: string | null; correlation_key: string | null;
  correlation_status: "PENDING" | "CORRELATED" | "DUPLICATE"; investigation_status: string; duplicate_of_id: string | null;
  case_id: string | null; case_ref: string | null; amount: string | null; currency: string | null; merchant_ref: string | null;
  merchant_name: string | null;
}
export interface AlertDetail extends Alert { transaction: Record<string, unknown> | null; related_alerts: Alert[] }

export interface CaseItem {
  id: string; case_ref: string; status: CaseStatus; priority: RiskLevel; risk_score: number | null; risk_level: RiskLevel | null;
  account_token: string; total_amount: string; currency: string; primary_transaction_ref: string | null;
  evidence_completeness: string; is_evidence_complete: boolean; assigned_to_id: string | null; assignee_name: string | null;
  alert_count: number; disposition: Disposition | null; verification_status: string | null; is_historical: boolean; pending_approval: boolean;
  created_at: string; updated_at: string;
}

export interface Evidence {
  id: string; evidence_ref: string; evidence_type: string; source_system: string; source_record_id: string | null;
  description: string; facts: Record<string, unknown>; observed_at: string; completeness: string; transaction_ref: string | null;
  retrieval_status: "RETRIEVED" | "PARTIAL" | "UNAVAILABLE" | "FAILED"; error_detail: string | null;
}

export interface Indicator {
  code: string; name: string; triggered: boolean; weight: number; score_contribution: number; threshold: string;
  observed_value: string | null; explanation: string; evidence_refs: string[]; data_available: boolean;
}
export interface Hypothesis {
  title: string; description: string; supporting_indicators: string[]; contradicting_indicators: string[];
  plausibility: "more_plausible" | "plausible" | "less_plausible";
}
export interface VerifiedFact { statement: string; source_system: string; source_record_id: string | null; evidence_ref: string }

export interface RiskAnalysis {
  id: string; version: number; risk_score: number; risk_level: RiskLevel; rule_set_version: string; indicators: Indicator[];
  verified_facts: VerifiedFact[]; ai_summary: string | null; ai_interpretations: string[]; hypotheses: Hypothesis[];
  missing_information: string[]; recommended_actions: { action_type: string; rationale: string }[]; security_flags: string[];
  llm_provider: string; llm_model: string | null; llm_output_valid: boolean; created_at: string;
}

export interface Approval { id: string; action_type: string; proposed_by: string; status: string; reason: string | null; policy_version: string; decided_at: string | null; created_at: string }

export interface Execution {
  id: string; workflow_run_id: string; correlation_id: string | null; case_id: string | null; alert_id: string | null; agent_name: string;
  node_name: string; status: "RUNNING" | "SUCCEEDED" | "FAILED" | "SKIPPED" | "BLOCKED"; started_at: string; finished_at: string | null;
  duration_ms: number | null; input_summary: Record<string, unknown>; output_summary: Record<string, unknown>; error: string | null;
  retry_count: number; case_ref: string | null;
}

export interface AuditEntry {
  id: string; occurred_at: string; actor_type: "USER" | "AGENT" | "SYSTEM"; actor_id: string | null; actor_name: string; action: string;
  entity_type: string; entity_id: string | null; case_id: string | null; previous_state: Record<string, unknown> | null;
  new_state: Record<string, unknown> | null; result: "SUCCESS" | "FAILURE" | "BLOCKED" | "REJECTED"; correlation_id: string | null;
  detail: Record<string, unknown> | null; case_ref: string | null;
}

export interface StatusHistoryEntry { status: CaseStatus; at: string; by: string; note: string | null }

export interface CaseDetail extends CaseItem {
  idempotency_key: string; correlation_id: string; correlation_key: string; summary: string | null; missing_evidence: string[];
  disposition_note: string | null; disposition_by_name: string | null; disposition_at: string | null; disposition_approved_by_name: string | null; pending_disposition: PendingDisposition | null; policy_version: string | null;
  verification_detail: { checks?: { name: string; passed: boolean; expected: unknown; actual: unknown }[]; verified_at?: string; operation?: string } | null;
  status_history: StatusHistoryEntry[]; window_start: string | null; window_end: string | null; version: number;
  investigation_started_at: string | null; investigation_completed_at: string | null; alerts: Alert[]; evidence: Evidence[];
  analysis: RiskAnalysis | null; analysis_history: { version: number; risk_score: number; risk_level: RiskLevel; created_at: string }[];
  transactions: Record<string, string | null>[]; merchants: Record<string, string>[]; devices: Record<string, string | boolean>[];
  history: { account_history: Record<string, unknown> | null; prior: Record<string, unknown> | null } | null;
  approvals: Approval[]; executions: Execution[];
}

export interface PendingDisposition {
  approval_id: string; disposition: Disposition; note: string | null; proposed_by_id: string; proposed_by: string; proposed_at: string; expires_at: string;
}

export interface OperationResult {
  case_id: string; case_ref: string; status: CaseStatus; verified: boolean;
  checks: { name: string; passed: boolean; expected: unknown; actual: unknown }[]; reconciled: boolean; attempts: number; idempotent_replay: boolean;
  pending_approval: boolean; approval_id: string | null;
}

export interface Overview {
  total_alerts: number; alerts_last_24h: number; duplicate_alerts: number; duplicate_rate: number; total_cases: number; open_cases: number;
  awaiting_review: number; verified_cases: number; escalated_cases: number; avg_investigation_seconds: number | null;
  evidence_completeness: number; incomplete_cases: number; blocked_actions: number; verified_writes: number;
  false_positive_rate: number | null; dispositions: Record<string, number>;
}
export interface Metrics {
  alert_trend: { date: string; alerts: number; duplicates: number }[];
  risk_distribution: { level: RiskLevel; count: number }[];
  case_status: { status: CaseStatus; count: number }[];
  agent_performance: { agent: string; executions: number; avg_duration_ms: number; failures: number }[];
}

export interface Connector {
  connector_name: string; display_name: string; status: "HEALTHY" | "DEGRADED" | "DOWN"; latency_ms: number | null;
  last_checked_at: string | null; last_error: string | null; failure_mode: string; success_count: number; failure_count: number; is_mock: boolean;
}
export interface AgentSummary {
  agent_name: string; executions: number; avg_duration_ms: number; last_execution_at: string | null; total_retries: number;
  by_status: Record<string, number>; last_status: string | null; last_error: string | null;
}
export interface Scenario { key: string; title: string; description: string }
export interface ReplayResponse {
  mode: string; scenario: string | null; account_token: string | null; submitted: number; accepted: number; duplicate_events: number;
  rejected: number; alert_ids: string[]; notes: string[];
}
export interface Controls {
  controls: Record<string, { enabled: boolean; reason: string | null; updated_by: string | null; updated_at: string | null }>;
  queue_depth: number; processed: number | null; failed: number | null;
}
export interface Health { environment: string; llm_provider: string; queue_backend: string; checkpointer: string; policy_version: string; risk_policy_version: string }
export interface ApiErrorBody { error: { code: string; message: string; details?: Record<string, unknown> } }

export interface DeadLetter {
  id: string; event_id: string | null; reason: string; errors: { loc?: string; msg: string }[]; replayed: boolean;
  source: string | null; event_type: string | null; created_at: string;
}

export interface RiskParameters {
  currency: string; velocity_window_minutes: number | string; velocity_min_count: number | string; new_device_hours: number | string;
  amount_multiplier: number | string; amount_floor: number | string; shared_device_accounts: number | string; min_history: number | string;
  alert_threshold: number | string; medium_from: number | string; high_from: number | string; critical_from: number | string;
  high_risk_mccs: Record<string, string>; weights: Record<string, number>; alert_points: Record<string, number>;
}
export interface PolicyReference {
  title: string; clause: string | null; url: string | null; summary: string | null; applies_to: string[]; compliance_reviewed: boolean;
}
export interface RiskPolicyVersion {
  id: string | null; version: string; status: "DRAFT" | "PUBLISHED" | "RETIRED" | "DISCARDED"; parameters: RiskParameters; references: PolicyReference[];
  change_note: string | null; author_id: string | null; author: string | null; published_by: string | null; published_at: string | null;
}
export interface FeedClient { id: string; name: string; is_active: boolean; created_at: string; last_used_at: string | null; revoked_at: string | null }
