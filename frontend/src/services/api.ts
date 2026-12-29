import type {
  AgentSummary, Alert, AlertDetail, AuditEntry, CaseDetail, CaseItem, Connector, Controls, DeadLetter, Disposition, Evidence, Execution, FeedClient, Health,
  MeResponse, Metrics, OperationResult, Overview, Page, PolicyReference, ReplayResponse, RiskParameters, RiskPolicyVersion, Role, Scenario, SignupRequest, TokenResponse, User,
} from "@/types/api";

const BASE = import.meta.env.VITE_API_BASE_URL ?? "/api/v1";
const TOKEN_KEY = "finflow.token";

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string, public details?: Record<string, unknown>) {
    super(message);
  }
}

export const tokenStore = {
  get: () => sessionStorage.getItem(TOKEN_KEY),
  set: (t: string) => sessionStorage.setItem(TOKEN_KEY, t),
  clear: () => sessionStorage.removeItem(TOKEN_KEY),
};

type Params = Record<string, string | number | boolean | undefined | null>;

function qs(params?: Params): string {
  if (!params) return "";
  const p = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => {
    if (v !== undefined && v !== null && v !== "") p.set(k, String(v));
  });
  const s = p.toString();
  return s ? `?${s}` : "";
}

async function request<T>(path: string, init: RequestInit & { params?: Params } = {}): Promise<T> {
  const headers = new Headers(init.headers);
  const token = tokenStore.get();
  if (token) headers.set("Authorization", `Bearer ${token}`);
  if (init.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  const res = await fetch(`${BASE}${path}${qs(init.params)}`, { ...init, headers });
  if (res.status === 401 && token) {
    tokenStore.clear();
    sessionStorage.setItem("finflow.sessionExpired", "1");
    window.dispatchEvent(new Event("finflow:unauthorized"));
  }
  const text = await res.text();
  let body: any = null; // eslint-disable-line @typescript-eslint/no-explicit-any
  if (text) {
    try {
      body = JSON.parse(text);
    } catch {
      // Proxy/gateway error pages are HTML; keep the HTTP status instead of surfacing a JSON parse error.
      if (!res.ok) throw new ApiError(res.status, "http_error", res.status >= 500 ? "The service is temporarily unavailable. Try again shortly." : res.statusText);
      throw new ApiError(res.status, "invalid_response", "Unexpected response from the server.");
    }
  }
  if (!res.ok) {
    const err = body?.error ?? {};
    throw new ApiError(res.status, err.code ?? "error", err.message ?? res.statusText, err.details);
  }
  return body as T;
}

const post = <T,>(path: string, body?: unknown, headers?: HeadersInit) =>
  request<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body), headers });

interface PolicyDraft { parameters: RiskParameters; references: PolicyReference[]; change_note: string }

export const api = {
  login: (email: string, password: string) => post<TokenResponse>("/auth/login", { email, password }),
  authConfig: () => request<{ mode: "local" | "entra" | "both"; first_account: boolean }>("/auth/config"),
  signup: (body: { full_name: string; email: string; password: string }) => post<{ status: "active" | "pending" }>("/auth/signup", body),
  signups: () => request<SignupRequest[]>("/auth/signups"),
  approveSignup: (id: string, role: Role) => post<User>(`/auth/signups/${id}/approve`, { role }),
  declineSignup: (id: string) => post<null>(`/auth/signups/${id}/decline`),
  ssoStartUrl: `${BASE}/auth/sso/start`,
  ssoExchange: (code: string) => post<TokenResponse>("/auth/sso/exchange", { code }),
  me: () => request<MeResponse>("/auth/me"),
  users: () => request<User[]>("/auth/users"),
  health: () => request<Health>("/system/info"),

  overview: () => request<Overview>("/dashboard/overview"),
  metrics: (days = 14) => request<Metrics>("/dashboard/metrics", { params: { days } }),

  alerts: (params: Params) => request<Page<Alert>>("/alerts", { params }),
  alert: (id: string) => request<AlertDetail>(`/alerts/${id}`),
  scenarios: () => request<Scenario[]>("/alerts/scenarios"),
  replayScenario: (scenario: string) => post<ReplayResponse>("/alerts/replay", { scenario }),
  replayAlerts: (alert_ids: string[]) => post<ReplayResponse>("/alerts/replay", { alert_ids }),
  deadLetters: (params: Params = {}) => request<Page<DeadLetter>>("/alerts/dead-letters", { params }),
  replayDeadLetters: (dead_letter_ids: string[]) => post<ReplayResponse>("/alerts/replay", { dead_letter_ids }),

  cases: (params: Params) => request<Page<CaseItem>>("/cases", { params }),
  case: (id: string) => request<CaseDetail>(`/cases/${id}`),
  caseEvidence: (id: string) => request<Evidence[]>(`/cases/${id}/evidence`),
  caseAudit: (id: string) => request<AuditEntry[]>(`/cases/${id}/audit`),
  createCase: (alert_ids: string[]) => post<{ case_id: string; case_ref: string }>("/cases", { alert_ids }),
  investigate: (id: string) => post<{ case_id: string; queued: boolean; outcome: string | null }>(`/cases/${id}/investigate`),
  assign: (id: string, analyst_id: string) => post<OperationResult>(`/cases/${id}/assign`, { analyst_id }),
  disposition: (id: string, disposition: Disposition, note: string | null, idempotencyKey: string) =>
    post<OperationResult>(`/cases/${id}/disposition`, { disposition, note }, { "Idempotency-Key": idempotencyKey }),
  decideDisposition: (id: string, approvalId: string, decision: "approve" | "reject", note: string | null) =>
    post<OperationResult>(`/cases/${id}/disposition/approvals/${approvalId}`, { decision, note }),
  requestAction: (id: string, action_type: string, reason?: string) => post<{ action_type: string; status: string }>(`/cases/${id}/actions`, { action_type, reason }),
  reconcile: (id: string) => post<{ consistent: boolean; findings: unknown[]; repaired: string[]; authoritative_status: string }>(`/cases/${id}/reconcile`),
  exportCase: (id: string) => post<{ case_ref: string; location: string }>(`/cases/${id}/export`),

  agentSummary: () => request<AgentSummary[]>("/agents/summary"),
  executions: (params: Params) => request<Page<Execution>>("/agents/executions", { params }),
  execution: (id: string) => request<{ execution: Execution; workflow_steps: Execution[] }>(`/agents/executions/${id}`),

  audit: (params: Params) => request<Page<AuditEntry>>("/audit", { params }),
  auditActions: () => request<string[]>("/audit/actions"),

  connectors: () => request<Connector[]>("/connectors/status"),
  setFault: (name: string, failure_mode: string) => post<Connector>(`/connectors/${name}/fault`, { failure_mode }),
  policies: () => request<RiskPolicyVersion[]>("/policies"),
  createPolicy: (body: PolicyDraft) => post<RiskPolicyVersion>("/policies", body),
  editPolicy: (id: string, body: PolicyDraft) => request<RiskPolicyVersion>(`/policies/${id}`, { method: "PUT", body: JSON.stringify(body) }),
  policyAction: (id: string, action: "publish" | "discard") => post<RiskPolicyVersion>(`/policies/${id}/${action}`),
  feedClients: () => request<FeedClient[]>("/feed/clients"),
  createFeedClient: (name: string) => post<FeedClient & { token: string }>("/feed/clients", { name }),
  revokeFeedClient: (id: string) => post<FeedClient>(`/feed/clients/${id}/revoke`),
  controls: () => request<Controls>("/system/controls"),
  setControl: (key: string, enabled: boolean, reason?: string) =>
    request<{ key: string; enabled: boolean; resumed_alerts: number }>(`/system/controls/${key}`, { method: "PUT", body: JSON.stringify({ enabled, reason }) }),
};
