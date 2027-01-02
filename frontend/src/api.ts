// src/api.ts
// InfraGenie API client — talks to the FastAPI backend at VITE_API_URL

const BASE_URL = (import.meta as any).env?.VITE_API_URL || 'http://localhost:8000';

function getAuthHeaders(): Record<string, string> {
  const token = localStorage.getItem('access_token');
  return token ? { Authorization: `Bearer ${token}` } : {};
}

/** Thrown when the API returns 403 — usually means the user has no org membership. */
/** Error for a non-2xx API response. `code` carries a structured backend error code when present. */
export class ApiError extends Error {
  readonly status: number;
  readonly code?: string;
  constructor(message: string, status: number, code?: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
  }
}

export class ForbiddenError extends ApiError {
  constructor(message: string, code?: string) {
    super(message, 403, code);
    this.name = 'ForbiddenError';
  }
}

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = {
    ...getAuthHeaders(),
    ...(options.headers || {}),
  };
  const res = await fetch(`${BASE_URL}${path}`, { ...options, headers });
  if (res.status === 401) {
    localStorage.removeItem('access_token');
  }
  if (!res.ok) {
    const fallback = `API Error ${res.status}`;
    const contentType = res.headers.get('content-type') || '';
    let message = fallback;
    let code: string | undefined;

    if (contentType.includes('application/json')) {
      const errorBody = await res.json().catch(() => null);
      const detail = errorBody?.detail;
      if (typeof errorBody?.error_code === 'string') code = errorBody.error_code;

      if (typeof detail === 'string') {
        message = detail;
      } else if (Array.isArray(detail)) {
        message = detail
          .map((item) => item?.msg)
          .filter(Boolean)
          .join(', ') || fallback;
      } else if (typeof errorBody?.message === 'string') {
        message = errorBody.message;
      }
    } else {
      message = (await res.text().catch(() => '')) || fallback;
    }

    if (res.status === 403) throw new ForbiddenError(message, code);
    throw new ApiError(message, res.status, code);
  }
  return res.json();
}

// ── Types ─────────────────────────────────────────────────────────────────

export type UserRole = 'user' | 'organization' | 'developer' | 'devops_engineer' | 'admin';

export interface User {
  id: string;
  email: string;
  username: string;
  role: UserRole;
  is_active: boolean;
  current_org_id?: string | null;
}

// ── Organizations ─────────────────────────────────────────────────────────────

export interface Organization {
  id: string;
  name: string;
  slug: string;
}

export interface AuditLogEntry {
  id: string;
  action: string;
  target_type?: string;
  target_id?: string;
  created_at: string;
}

export interface TokenResponse {
  access_token: string;
  token_type?: string;
  user: User;
}

export interface EmailOtpRequestResponse {
  message: string;
  expires_in_minutes: number;
  dev_otp?: string;
}

export interface EmailOtpVerifyResponse {
  message: string;
}

// Mirrors the `StaticAnalysis` shape embedded inside deployment_plan.analysis.static
export interface StaticAnalysisData {
  summary: {
    primary_language?: string;
    primary_framework?: string;
    package_manager?: string;
    total_files?: number;
    source_files?: number;
    test_files?: number;
    doc_files?: number;
    total_loc?: number;
  };
  languages: Array<{ name: string; files: number; loc: number }>;
  frameworks: Array<{ name: string; version?: string }>;
  build_tools: Array<{ name: string; version?: string }>;
  tests: Array<{ name: string; version?: string }>;
  linters_formatters: Array<{ name: string; version?: string }>;
  databases_orms: Array<{ name: string; version?: string }>;
  cloud_sdks: Array<{ name: string; version?: string }>;
  entry_points: string[];
  environment_variables_hint: string[];
  containerization: { has_dockerfile: boolean; has_docker_compose: boolean; docker_services?: string[] };
  ci_cd: { present: boolean; systems?: string[] };
  has_database_hint?: boolean;
}

export interface ProjectAnalysis {
  language?: string;
  framework?: string;
  has_database?: boolean;
  has_frontend?: boolean;
  complexity?: string;
  recommended_strategy?: string;
  notes?: string;
  raw?: string;
  /** Rich static-analysis payload now embedded directly on the analysis object. */
  static?: StaticAnalysisData;
}

export interface DiscoveredApp {
  name: string;
  type: string;
  port?: number;
  tech?: string;
  /** Folder of the service, relative to the repository root. */
  path?: string;
}

// ── Architecture diagram types ───────────────────────────────────────────────

export interface ArchNode {
  id: string;
  label: string;
  /** Semantic category used for icon / colour in the diagram */
  type:
    | 'service'
    | 'database'
    | 'cache'
    | 'queue'
    | 'gateway'
    | 'storage'
    | 'frontend'
    | 'cdn'
    | 'auth'
    | 'monitoring';
  description?: string;
}

export interface ArchEdge {
  source: string;
  target: string;
  label?: string;
}

export interface ArchitectureGraph {
  nodes: ArchNode[];
  edges: ArchEdge[];
  /** Scalability / resilience recommendations */
  notes: string[];
}

export interface DeploymentPlan {
  analysis?: ProjectAnalysis;
  discovered_apps?: DiscoveredApp[];
  strategy?: string;
  docker?: string;
  terraform?: TerraformArtifact | string;
  kubernetes?: string;
  cicd?: string;
  /** Structured graph (new) or plain-text string (legacy projects) */
  architecture?: ArchitectureGraph | string;
  monitoring?: string;
  security?: string;
  cost_estimate?: string;
}

export interface TerraformArtifact {
  files: Record<string, string>;
  resource_specifications?: Array<{
    type: string;
    name: string;
    components: string[];
    purpose?: string;
  }> | null;
}

// Shape of the rich static-analysis result attached to a project after analysis.
// Mirrors what backend/static_analysis.py emits as `analyze_repo_static()`.
// Kept for backwards compatibility — new code should read from
// deployment_plan.analysis.static instead.
/** @deprecated Use `deployment_plan.analysis.static` (StaticAnalysisData) instead. */
export type DetailedAnalysis = StaticAnalysisData;

export type InfraProfile = 'basic' | 'scalable';

export interface Project {
  id: string;
  name: string;
  description: string;
  source_type: string;
  github_url?: string;
  status: string;
  infra_profile?: InfraProfile;
  analysis_result?: ProjectAnalysis;
  deployment_plan?: DeploymentPlan;
  detailed_analysis?: DetailedAnalysis;
  logs?: LogEntry[];
  created_at: string;
  updated_at: string;
}

// ── Auth ─────────────────────────────────────────────────────────────────

export async function register(payload: {
  email: string;
  username: string;
  password: string;
  role: UserRole;
  org_name?: string;
}): Promise<TokenResponse> {
  const data = await request<TokenResponse>('/auth/register', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  localStorage.setItem('access_token', data.access_token);
  return data;
}

export async function requestEmailOtp(payload: { email: string }): Promise<EmailOtpRequestResponse> {
  return request<EmailOtpRequestResponse>('/auth/email-otp/request', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export async function verifyEmailOtp(payload: { email: string; otp: string }): Promise<EmailOtpVerifyResponse> {
  return request<EmailOtpVerifyResponse>('/auth/email-otp/verify', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export async function login(payload: { email: string; password: string }): Promise<TokenResponse> {
  const form = new URLSearchParams();
  form.append('username', payload.email);
  form.append('password', payload.password);

  const data = await request<TokenResponse>('/auth/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: form.toString(),
  });
  localStorage.setItem('access_token', data.access_token);
  return data;
}

export function logout() {
  localStorage.removeItem('access_token');
}

export async function getMe(): Promise<User> {
  return request<User>('/auth/me');
}

// ── Projects ─────────────────────────────────────────────────────────────

export async function listProjects(): Promise<Project[]> {
  return request<Project[]>('/projects');
}

export async function createProject(payload: {
  name: string;
  description?: string;
  source_type: string;
  github_url?: string;
  infra_profile?: InfraProfile;
}): Promise<Project> {
  return request<Project>('/projects', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export async function getProject(projectId: string): Promise<Project> {
  return request<Project>(`/projects/${projectId}`);
}

export async function deleteProject(projectId: string) {
  return request(`/projects/${projectId}`, { method: 'DELETE' });
}

export async function uploadProjectFile(projectId: string, file: File) {
  const formData = new FormData();
  formData.append('file', file);
  return request<Project>(`/projects/${projectId}/upload`, {
    method: 'POST',
    body: formData,
  });
}

/** Re-run analysis. Pass `infraProfile` to switch profiles; omit to keep the current one. */
export async function analyzeProject(projectId: string, infraProfile?: InfraProfile) {
  return request<Project>(`/projects/${projectId}/analyze`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(infraProfile ? { infra_profile: infraProfile } : {}),
  });
}

export interface LogEntry {
  ts: string;
  level: 'info' | 'success' | 'error' | 'system';
  agent: string;
  message: string;
  /** Extended level field used for LLM-streamed tokens. */
  kind?: string;
  /** True when the entry is a live-streamed LLM token chunk. */
  streaming?: boolean;
}

/** Fetch all persisted log lines for a project (used on drawer open). */
export async function getProjectLogs(projectId: string): Promise<LogEntry[]> {
  const data = await request<{ logs: LogEntry[] }>(`/projects/${projectId}/logs`);
  return data.logs || [];
}

/**
 * Open an SSE connection to stream live analysis logs.
 * Returns a cleanup function — call it to close the connection.
 */
export function streamProjectLogs(opts: {
  projectId: string;
  onLog: (entry: LogEntry) => void;
  onDone: () => void;
  onError?: (err: unknown) => void;
}): () => void {
  const { projectId, onLog, onDone, onError } = opts;
  const token = localStorage.getItem('access_token');
  const url = `${BASE_URL}/projects/${encodeURIComponent(projectId)}/logs/stream`;

  // SSE doesn't support custom headers natively — pass token as query param
  const fullUrl = `${url}?token=${encodeURIComponent(token || '')}`;

  // Use fetch + ReadableStream so we can pass the auth header properly
  const controller = new AbortController();

  (async () => {
    try {
      const res = await fetch(fullUrl, {
        headers: { Authorization: `Bearer ${token}` },
        signal: controller.signal,
      });
      if (!res.ok || !res.body) {
        onError?.(new Error(`SSE connect failed: ${res.status}`));
        return;
      }
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        // SSE events are separated by double newlines
        const parts = buffer.split('\n\n');
        buffer = parts.pop() ?? '';

        for (const part of parts) {
          for (const line of part.split('\n')) {
            if (line.startsWith('data: ')) {
              const payload = line.slice(6).trim();
              if (!payload) continue;
              try {
                const parsed = JSON.parse(payload);
                if (parsed.__done__) {
                  onDone();
                  return;
                }
                onLog(parsed as LogEntry);
              } catch {
                // ignore malformed lines / keep-alive comments
              }
            }
          }
        }
      }
      onDone();
    } catch (err: unknown) {
      if ((err as { name?: string }).name !== 'AbortError') {
        onError?.(err);
      }
    }
  })();

  // Return cleanup
  return () => controller.abort();
}

// ── Deployments ──────────────────────────────────────────────────────────

export async function listDeployments(projectId: string) {
  return request(`/projects/${projectId}/deployments`);
}

export interface DeploymentResourceChange {
  address: string;
  type: string;
  name: string;
  action: 'create' | 'modify' | 'destroy' | 'replace' | string;
  actions: string[];
}

export interface DeploymentPlanSummary {
  resources: DeploymentResourceChange[];
  create: number;
  modify: number;
  destroy: number;
  replace: number;
  /** Already created by an earlier attempt and kept as they are. */
  unchanged?: number;
  has_destructive_changes: boolean;
  estimated_cost?: number | null;
}

export interface DeploymentResolution {
  id: string;
  label: string;
  description: string;
  params: Record<string, unknown>;
  recommended: boolean;
}

/** Structured failure: the actual error plus server-computed fixes. */
export interface DeploymentFailure {
  stage: string;
  title: string;
  detail: string;
  suggestion: string;
  resolutions: DeploymentResolution[];
  raw: string;
}

export interface Deployment {
  id: string;
  project_id: string;
  cloud_account_id?: string | null;
  status: string;
  environment: string;
  region?: string | null;
  artifacts?: Record<string, unknown> | null;
  agent_logs?: Record<string, unknown> | null;
  plan_summary?: DeploymentPlanSummary | null;
  terraform_plan?: string | null;
  plan_created_at?: string | null;
  error_message?: string | null;
  failure_details?: DeploymentFailure | null;
  deployment_outputs?: Record<string, unknown> | null;
  approved_at?: string | null;
  started_at?: string | null;
  apply_started_at?: string | null;
  completed_at?: string | null;
  created_at: string;
  updated_at?: string | null;
}

export interface DeploymentPlanReview {
  deployment_id: string;
  status: string;
  account_id: string | null;
  region: string | null;
  environment?: string | null;
  project_name?: string | null;
  summary: DeploymentPlanSummary | null;
  terraform_plan: string | null;
  plan_created_at?: string | null;
  error_message: string | null;
}

export async function createDeployment(payload: {
  project_id: string;
  cloud_account_id: string;
  environment?: string;
  region?: string;
}): Promise<Deployment> {
  return request<Deployment>('/api/deployments', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

// ── Ansible (server configuration) ───────────────────────────────────────────

export interface AnsibleRunSummary {
  id: string;
  deployment_id: string;
  playbook: string;
  status: 'queued' | 'running' | 'succeeded' | 'failed';
  trigger: 'manual' | 'deployment';
  return_code: number | null;
  /** PLAY RECAP per host: ok / changed / unreachable / failed / ... */
  recap: Record<string, Record<string, number>>;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
}

export interface AnsibleRun extends AnsibleRunSummary {
  log: string;
}

export interface AnsibleDeploymentListItem {
  deployment_id: string;
  project_name: string;
  status: string | null;
  region: string | null;
  server_ip: string | null;
  last_run: AnsibleRunSummary | null;
}

export interface AnsiblePlaybook {
  id: string;
  label: string;
  description: string;
}

export interface AnsibleFile {
  path: string;
  size: number;
  redacted: boolean;
}

export interface DeploymentAnsible {
  deployment_id: string;
  project_name: string;
  status: string | null;
  server: { host: string; user: string } | null;
  files: AnsibleFile[];
  playbooks: AnsiblePlaybook[];
  runs: AnsibleRunSummary[];
  can_run: boolean;
  run_blocked_reason: string | null;
}

export async function listAnsibleDeployments(): Promise<AnsibleDeploymentListItem[]> {
  return request<AnsibleDeploymentListItem[]>('/api/ansible/deployments');
}

export async function getDeploymentAnsible(deploymentId: string): Promise<DeploymentAnsible> {
  return request<DeploymentAnsible>(`/api/deployments/${encodeURIComponent(deploymentId)}/ansible`);
}

export async function getAnsibleFile(deploymentId: string, path: string): Promise<{ path: string; content: string }> {
  return request<{ path: string; content: string }>(
    `/api/deployments/${encodeURIComponent(deploymentId)}/ansible/file?path=${encodeURIComponent(path)}`,
  );
}

export async function startAnsibleRun(deploymentId: string, playbook: string): Promise<AnsibleRunSummary> {
  return request<AnsibleRunSummary>(`/api/deployments/${encodeURIComponent(deploymentId)}/ansible/runs`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ playbook }),
  });
}

export async function getAnsibleRun(runId: string): Promise<AnsibleRun> {
  return request<AnsibleRun>(`/api/ansible/runs/${encodeURIComponent(runId)}`);
}

export async function getDeployment(deploymentId: string): Promise<Deployment> {
  return request<Deployment>(`/api/deployments/${encodeURIComponent(deploymentId)}`);
}

export async function getDeploymentPlan(deploymentId: string): Promise<DeploymentPlanReview> {
  return request<DeploymentPlanReview>(`/api/deployments/${encodeURIComponent(deploymentId)}/plan`);
}

export async function approveDeployment(deploymentId: string, approved: boolean): Promise<Deployment> {
  return request<Deployment>(`/api/deployments/${encodeURIComponent(deploymentId)}/approve`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ approved }),
  });
}

/** Apply one of the resolutions stored in `failure_details` (by index). */
export async function resolveDeployment(deploymentId: string, option: number): Promise<Deployment> {
  return request<Deployment>(`/api/deployments/${encodeURIComponent(deploymentId)}/resolve`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ option }),
  });
}

export async function applyDeployment(deploymentId: string): Promise<Deployment> {
  return request<Deployment>(`/api/deployments/${encodeURIComponent(deploymentId)}/apply`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({}),
  });
}

export interface DeploymentStrategyComponent {
  name: string;
  component_type: string;
  target: string;
  artifact_type: string;
  dependencies: string[];
  health_check_required: boolean;
  rationale: string;
  assumptions: string[];
  exposed_ports: number[];
}

export interface DeploymentCostEstimate {
  monthly_usd_low: number | null;
  monthly_usd_high: number | null;
  currency: string;
  assumptions: string[];
  disclaimer: string;
}

export interface DeploymentStrategyData {
  strategy_version: number;
  deployment_id: string;
  project_id: string;
  created_at: string;
  components: DeploymentStrategyComponent[];
  primary_target: string;
  description: string;
  rationale: string;
  limitations: string[];
  unsupported_requirements: string[];
  cost_estimate: DeploymentCostEstimate | null;
  confidence: string;
  unresolved_requirements: string[];
  is_valid: boolean;
  validation_errors: string[];
  strategy_digest: string | null;
}

export interface DeploymentStrategyResponse {
  deployment_id: string;
  status: string;
  strategy: DeploymentStrategyData | null;
  strategy_digest: string | null;
}

export async function getDeploymentStrategy(deploymentId: string): Promise<DeploymentStrategyResponse> {
  return request<DeploymentStrategyResponse>(
    `/api/deployments/${encodeURIComponent(deploymentId)}/strategy`
  );
}

export interface DeploymentResults {
  deployment_id: string;
  project_name: string | null;
  status: string;
  region: string | null;
  environment: string;
  account_id_masked: string | null;
  infra_status: string | null;
  app_deploy_status: string | null;
  verification_status: string | null;
  verification_results: Record<string, unknown> | null;
  outputs: Record<string, unknown>;
  endpoint: string | null;
  duration_seconds: number | null;
  apply_started_at: string | null;
  completed_at: string | null;
  error_message: string | null;
  plan_summary: DeploymentPlanSummary | null;
  can_rollback: boolean;
  /** Marked as rolling back, but no worker job is running it. */
  rollback_stalled: boolean;
  rollback: DeploymentRollback | null;
}

export interface DeploymentRollback {
  started_at?: string;
  finished_at?: string;
  duration_seconds?: number;
  /** Terraform addresses that were destroyed. */
  destroyed?: string[];
  notes?: string[];
  error?: string | null;
  check?: RollbackCheck | null;
}

/** Whether AWS still has any resource the rollback had to remove. */
export interface RollbackCheck {
  status: 'checking' | 'clean' | 'found' | 'unknown' | 'error';
  checked?: number;
  /** Terraform addresses AWS still reports. */
  remaining?: string[];
  error?: string;
  checked_at?: string;
}

/** Start a read-only check in AWS; poll getDeploymentResults for the answer. */
export async function checkRollback(deploymentId: string): Promise<{ check: RollbackCheck }> {
  return request<{ check: RollbackCheck }>(
    `/api/deployments/${encodeURIComponent(deploymentId)}/rollback/check`,
    { method: 'POST' },
  );
}

/** Destroy every AWS resource the deployment created. Irreversible. */
export async function rollbackDeployment(deploymentId: string): Promise<Deployment> {
  return request<Deployment>(`/api/deployments/${encodeURIComponent(deploymentId)}/rollback`, {
    method: 'POST',
  });
}

/** Remove a deployment record. Refused (409) while it still has AWS resources. */
export async function deleteDeployment(deploymentId: string): Promise<{ detail: string }> {
  return request<{ detail: string }>(`/api/deployments/${encodeURIComponent(deploymentId)}`, {
    method: 'DELETE',
  });
}

export async function getDeploymentResults(deploymentId: string): Promise<DeploymentResults> {
  return request<DeploymentResults>(
    `/api/deployments/${encodeURIComponent(deploymentId)}/results`
  );
}

// ── Reports ──────────────────────────────────────────────────────────────

export type ReportOutcome = 'deployed' | 'checks_failed' | 'failed' | 'rolled_back' | 'rollback_failed';

export interface ReportRow {
  id: string;
  project_id: string;
  project: string;
  outcome: ReportOutcome;
  created_at: string;
  environment: string | null;
  region: string | null;
  duration_seconds: number | null;
  person: string | null;
  resources: number | null;
  cost_low: number | null;
  cost_high: number | null;
}

export interface ReportResources {
  count: number;
  groups: { key: string; label: string; count: number; items: { name: string; count: number }[] }[];
}

export interface DeploymentReport {
  id: string;
  project_id: string;
  deployment_id: string | null;
  project: string;
  outcome: ReportOutcome;
  created_at: string;
  environment: string | null;
  region: string | null;
  aws_account: string | null;
  setup: string;
  live_url: string | null;
  person: string | null;
  approved_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  duration_seconds: number | null;
  parts: { name: string; kind: string; runs_on: string }[];
  resources: ReportResources;
  removed: (ReportResources & { notes: string[] }) | null;
  cost: { low: number; high: number; currency: string; assumptions: string[] } | null;
  security: {
    protected: { title: string; detail: string }[];
    attention: { level: 'high' | 'medium' | 'low'; title: string; detail: string; fix: string }[];
  };
  limitations: string[];
  checks: { name: string; passed: boolean; url: string | null; detail: string }[];
  problem: { title: string; reason: string; fix: string } | null;
  next_steps: { title: string; detail: string }[];
  /** What became of the deployment since; null for failures and rollbacks. */
  now: { state: 'live' | 'replaced' | 'changed' | 'rolling_back' | 'rolled_back' | 'rollback_failed' | 'deleted'; at: string | null } | null;
  monitoring: {
    since: string; until: string; uptime: number | null; checks: number; failed_checks: number;
    response: { part: string; ms: number }[];
    outages: { label: string; error: string | null; started_at: string; ended_at: string | null }[];
    outage_count: number;
  } | null;
}

export const listReports = (): Promise<ReportRow[]> => request('/api/reports');
export const getReport = (id: string): Promise<DeploymentReport> => request(`/api/reports/${id}`);

/** Saves the report as a PDF, with times in the viewer's time zone. */
export async function downloadReportPdf(report: DeploymentReport): Promise<void> {
  const offset = -new Date(report.created_at).getTimezoneOffset();
  const res = await fetch(`${BASE_URL}/api/reports/${report.id}/pdf?utc_offset=${offset}`, { headers: getAuthHeaders() });
  if (!res.ok) throw new ApiError('The PDF could not be created. Try again.', res.status);
  const url = URL.createObjectURL(await res.blob());
  const link = document.createElement('a');
  link.href = url;
  link.download = `${report.project.replace(/[^A-Za-z0-9]+/g, '-').replace(/^-|-$/g, '').toLowerCase() || 'project'}-report-${report.created_at.slice(0, 10)}.pdf`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

// ── Agents ─────────────────────────────────────────────────────────────────

export interface AgentInfo {
  agent_id: string;
  name: string;
  role: string;
  category: 'analysis' | 'artifacts' | 'operations';
  outputs: string[];
  description: string;
  optional: boolean;
  model: string;
  median_runtime_sec: number;
  enabled: boolean;
  runs: number;
  successes: number;
  last_run_at: string | null;
  updated_at: string | null;
}

export interface AgentListResponse {
  agents: AgentInfo[];
  core_agent_ids: string[];
  total: number;
  enabled: number;
}

export async function listAgents(): Promise<AgentListResponse> {
  return request<AgentListResponse>('/agents');
}

export async function getAgent(agentId: string): Promise<AgentInfo> {
  return request<AgentInfo>(`/agents/${encodeURIComponent(agentId)}`);
}

export async function setAgentEnabled(agentId: string, enabled: boolean): Promise<AgentInfo> {
  return request<AgentInfo>(`/agents/${encodeURIComponent(agentId)}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ enabled }),
  });
}

// ── Health check ─────────────────────────────────────────────────────────

export async function checkHealth() {
  return request('/health');
}

// ── Utility helpers ───────────────────────────────────────────────────────────

/** Format an ISO timestamp as a human-readable "time ago" string. */
export function timeAgo(iso?: string | null): string {
  if (!iso) return 'never';
  const diff = Date.now() - new Date(iso).getTime();
  if (diff < 0) return 'just now';
  const mins = Math.floor(diff / 60000);
  if (mins < 1) return 'just now';
  if (mins < 60) return `${mins}m ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `${hrs}h ago`;
  return `${Math.floor(hrs / 24)}d ago`;
}

/** Safe date parser — returns a valid Date or epoch on bad input. */
export function parseDate(iso?: string | null): Date {
  if (!iso) return new Date(0);
  const d = new Date(iso);
  return isNaN(d.getTime()) ? new Date(0) : d;
}

// ── Metrics overview ──────────────────────────────────────────────────────────

export interface MetricsOverview {
  projects: {
    total: number;
    deployed: number;
    failed: number;
    analyzing: number;
  };
  deployments: {
    total: number;
    success: number;
    running: number;
    failed: number;
    avg_duration_seconds: number;
  };
  languages: Array<{ name: string; count: number }>;
  with_docker: number;
}

export async function getMetricsOverview(): Promise<MetricsOverview> {
  return request<MetricsOverview>('/metrics/overview');
}

// ── Live monitoring (per project) ─────────────────────────────────────────────

export type MonitorStatus = 'up' | 'down' | 'unknown' | 'pending' | 'not_deployed';
export type MonitorRange = '1h' | '6h' | '24h' | '7d';

export interface MonitorPart {
  key: 'frontend' | 'backend';
  label: string;
  url: string;
  path: string;
  custom_path: boolean;
  /** True when error answers such as 404 also count as down. */
  strict: boolean;
  status: MonitorStatus;
  reason: string | null;
  since: string | null;
  checked_at: string | null;
  status_code: number | null;
  response_ms: number | null;
  // Only on the single-project answer:
  uptime_24h?: number | null;
  uptime_7d?: number | null;
  average_ms?: number | null;
  timeline?: { t: number; checks: number; failed: number }[];
}

interface MonitorState {
  id: string;
  name: string;
  environment: string | null;
  region: string | null;
  status: MonitorStatus;
  since: string | null;
  reason: string | null;
  parts: MonitorPart[];
}

export interface MonitoredProjectRow extends MonitorState {
  uptime_24h: number | null;
  response_ms: number | null;
}

export interface MonitoredProject extends MonitorState {
  deployed_at: string | null;
  check_interval_seconds: number;
  can_manage: boolean;
  uptime: Record<'24h' | '7d', { percent: number | null; since: string } | null>;
  outages: {
    id: string; part: string; label: string; error: string | null;
    started_at: string; ended_at: string | null; end_reason: 'recovered' | 'stopped' | null;
  }[];
}

export interface MonitorChart {
  id: string;
  title: string;
  about: string;
  unit: 'count' | 'percent' | 'ms' | 'gb';
  kind: 'bar' | 'line';
  /** Points are [unix seconds, value]; null means nothing was measured. */
  series: { part: string; label?: string; points: [number, number | null][] }[];
}

export interface MonitorCharts {
  period_seconds: number;
  charts: MonitorChart[];
  notes: string[];
  aws_error: string | null;
}

export interface MonitorLogLine { id: string; at: number; message: string; is_error: boolean }

export interface MonitorLogs {
  available: boolean;
  reason: string | null;
  lines: MonitorLogLine[];
  next_before: number | null;
  searched_to: number | null;
}

export async function listMonitoredProjects(): Promise<MonitoredProjectRow[]> {
  return request<MonitoredProjectRow[]>('/api/monitoring/projects');
}

export async function getMonitoredProject(projectId: string): Promise<MonitoredProject> {
  return request<MonitoredProject>(`/api/monitoring/projects/${projectId}`);
}

export async function getMonitorCharts(projectId: string, range: MonitorRange): Promise<MonitorCharts> {
  return request<MonitorCharts>(`/api/monitoring/projects/${projectId}/metrics?range=${range}`);
}

export async function getMonitorLogs(
  projectId: string, { q, errors, before }: { q: string; errors: boolean; before: number | null },
): Promise<MonitorLogs> {
  const params = new URLSearchParams({ q, errors: String(errors) });
  if (before !== null) params.set('before', String(before));
  return request<MonitorLogs>(`/api/monitoring/projects/${projectId}/logs?${params}`);
}

/** Tries the address first; one that fails is saved only with `force`. Null returns to automatic. */
export async function setMonitorPath(
  projectId: string, part: string, path: string | null, force: boolean,
): Promise<{ saved: boolean; path: string; error: string | null }> {
  return request(`/api/monitoring/projects/${projectId}/parts/${part}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ path, force }),
  });
}

// ── Security and cost overviews ───────────────────────────────────────────────

export interface ScannedAccount {
  id: string;
  /** Partly masked AWS account number. */
  account_id: string | null;
  region: string;
  discovered_at: string | null;
}

export type SecuritySeverity = 'critical' | 'high' | 'medium' | 'low';

export interface SecurityFinding {
  severity: SecuritySeverity;
  title: string;
  resource_type: string;
  resource: string;
  detail: string;
  fix: string;
  account_id: string | null;
  region: string;
}

export interface SecurityChecklist {
  id: string;
  name: string;
  sections: Array<{ title: string; items: string[] }>;
  /** Set instead of sections when the AI answered in free text. */
  text: string | null;
  error: string | null;
}

export interface SecurityOverview {
  accounts: ScannedAccount[];
  findings: SecurityFinding[];
  projects: SecurityChecklist[];
}

export async function getSecurityOverview(): Promise<SecurityOverview> {
  return request<SecurityOverview>('/api/security/overview');
}

export interface CostTotal { count: number; low: number; high: number }

export interface CostDeployment {
  id: string;
  project_id: string;
  project_name: string;
  environment: string | null;
  region: string | null;
  status: string | null;
  /** gone: still in our records, but the last AWS scan does not see it. */
  state: 'running' | 'in_progress' | 'leftover' | 'gone' | 'planned';
  resource_count: number;
  monthly_usd_low: number | null;
  monthly_usd_high: number | null;
  assumptions: string[];
}

export interface BilledResource {
  type: string;
  name: string;
  detail: string;
  note: string;
  deployment_id: string | null;
  project_name: string | null;
  leftover: boolean;
}

export interface CostOverview {
  totals: { running: CostTotal; leftover: CostTotal };
  deployments: CostDeployment[];
  accounts: Array<ScannedAccount & { resources: BilledResource[] }>;
}

/** One deployment's monthly cost by AWS service, at AWS list prices. */
export interface DeploymentCost {
  id: string;
  project_id: string;
  project_name: string;
  environment: string | null;
  region: string | null;
  status: string | null;
  in_aws: boolean;
  cost: {
    total: number; fixed: number; usage: number; max_total: number; copies: number; max_copies: number;
    services: { key: string; name: string; role: string; amount: number;
      lines: { label: string; amount: number | null; usage: boolean; formula: string }[] }[];
    missing: string[];
  } | null;
  error: string | null;
  created_at: string | null;
  so_far: number | null;
  estimate_low: number | null;
  estimate_high: number | null;
  assumptions: string[];
}

export const getDeploymentCost = (id: string): Promise<DeploymentCost> => request(`/api/cost/deployments/${id}`);

export async function getCostOverview(): Promise<CostOverview> {
  return request<CostOverview>('/api/cost/overview');
}

export interface InsightStep {
  priority: 'now' | 'soon' | 'later';
  title: string;
  detail: string;
  /** Button label; opens the deployment when deployment_id is set, else the page. */
  action: string;
  page: 'deployments' | 'security' | 'cost' | 'cloud-accounts' | 'projects';
  deployment_id: string | null;
}

export interface FailureCause {
  title: string;
  reason: string;
  fix: string;
  count: number;
  projects: string[];
  /** A newer deployment got beyond the step that failed. */
  passed: boolean;
  /** Newest deployment that failed this way. */
  deployment_id: string;
  last_seen: string | null;
}

export interface InsightsOverview {
  steps: InsightStep[];
  causes: FailureCause[];
}

export async function getInsightsOverview(): Promise<InsightsOverview> {
  return request<InsightsOverview>('/api/insights/overview');
}

// ── Organization management ───────────────────────────────────────────────────

export async function listOrgs(): Promise<Organization[]> {
  return request<Organization[]>('/orgs');
}

export async function createOrg(payload: { name: string }): Promise<Organization> {
  return request<Organization>('/orgs', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

export async function switchOrg(orgId: string): Promise<void> {
  return request<void>(`/orgs/${encodeURIComponent(orgId)}/switch`, { method: 'POST' });
}

export async function getAuditLog(limit = 50): Promise<AuditLogEntry[]> {
  return request<AuditLogEntry[]>(`/audit-log?limit=${limit}`);
}

// ── Cloud Accounts (AWS cross-account connection) ─────────────────────────────

export type CloudAccountStatus = 'PENDING' | 'VERIFYING' | 'CONNECTED' | 'FAILED' | 'DISCONNECTED';

export interface CloudAccountConnectRequest {
  account_id: string;
  region: string;
}

export interface CloudFormationTemplate {
  AWSTemplateFormatVersion: string;
  Description: string;
  Parameters: Record<string, unknown>;
  Resources: Record<string, unknown>;
  Outputs: Record<string, unknown>;
}

export interface CloudAccountConnectResponse {
  connection_id: string;
  provider: string;
  account_id: string;
  region: string;
  external_id: string;
  role_name: string;
  status: CloudAccountStatus;
  infragenie_account_id: string;
  cloudformation_template: CloudFormationTemplate;
}

export interface CloudAccountOut {
  id: string;
  provider: string;
  account_id: string;
  role_arn: string | null;
  region: string;
  status: CloudAccountStatus;
  connection_error: string | null;
  created_at: string;
  updated_at: string | null;
  last_verified_at: string | null;
  // Discovery metadata
  discovery_ran_at: string | null;
  discovery_summary: DiscoverySummary | null;
}

export interface CloudAccountVerifyRequest {
  role_arn: string;
}

export interface CloudAccountVerifyResponse {
  status: 'CONNECTED' | 'FAILED';
  account_id?: string;
  region?: string;
  role_arn?: string;
  last_verified_at?: string | null;
  message?: string;
  error_code?: string;
}

export interface CloudAccountDisconnectResponse {
  status: 'DISCONNECTED';
  message: string;
}

/** Step 1 — register the intent to connect and get the CFN template. */
export async function connectAWSAccount(
  payload: CloudAccountConnectRequest,
): Promise<CloudAccountConnectResponse> {
  return request<CloudAccountConnectResponse>('/api/cloud/aws/connect', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}

/** Resume an unfinished (PENDING/FAILED) connection — same External ID, fresh CFN template. */
export async function getAWSConnectionSetup(
  connectionId: string,
): Promise<CloudAccountConnectResponse> {
  return request<CloudAccountConnectResponse>(
    `/api/cloud/aws/${encodeURIComponent(connectionId)}/setup`,
  );
}

/** Step 2 — provide the Role ARN and trigger STS verification. */
export async function verifyAWSConnection(
  connectionId: string,
  payload: CloudAccountVerifyRequest,
): Promise<CloudAccountVerifyResponse> {
  return request<CloudAccountVerifyResponse>(
    `/api/cloud/aws/${encodeURIComponent(connectionId)}/verify`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    },
  );
}

/** List all AWS accounts the current user has connected. */
export async function listAWSConnections(): Promise<CloudAccountOut[]> {
  return request<CloudAccountOut[]>('/api/cloud/aws');
}

/** Soft-disconnect — removes the Infra Genie record, does NOT delete the IAM role. */
export async function disconnectAWSAccount(
  connectionId: string,
): Promise<CloudAccountDisconnectResponse> {
  return request<CloudAccountDisconnectResponse>(
    `/api/cloud/aws/${encodeURIComponent(connectionId)}`,
    { method: 'DELETE' },
  );
}

// ── AWS Discovery ─────────────────────────────────────────────────────────────

export interface DiscoverySummary {
  vpc_count: number;
  subnet_count: number;
  security_group_count: number;
  ec2_instance_count: number;
  ec2_by_state: Record<string, number>;
  load_balancer_count: number;
  lb_by_type: Record<string, number>;
  eks_cluster_count: number;
  rds_instance_count: number;
  rds_by_engine: Record<string, number>;
  s3_bucket_count: number;
  ecr_repo_count: number;
  iam_role_count: number;
  nat_gateway_count: number;
  igw_count: number;
}

export interface DiscoveryVpc {
  vpc_id: string;
  cidr: string;
  is_default: boolean;
  state: string;
  name: string;
}

export interface DiscoverySubnet {
  subnet_id: string;
  vpc_id: string;
  cidr: string;
  availability_zone: string;
  available_ip_count: number;
  map_public_ip_on_launch: boolean;
  state: string;
  name: string;
}

export interface DiscoverySecurityGroup {
  sg_id: string;
  name: string;
  description: string;
  vpc_id: string;
  inbound: Array<{ protocol: string; from_port: number | null; to_port: number | null; cidr_ranges: string[] }>;
  outbound: Array<{ protocol: string; from_port: number | null; to_port: number | null; cidr_ranges: string[] }>;
}

export interface DiscoveryEC2Instance {
  instance_id: string;
  instance_type: string;
  state: string;
  vpc_id: string;
  subnet_id: string;
  private_ip: string;
  public_ip: string;
  name: string;
  launch_time: string;
}

export interface DiscoveryEKSCluster {
  cluster_name: string;
  arn: string;
  status: string;
  kubernetes_version: string;
  endpoint: string;
  vpc_id: string;
  subnet_ids: string[];
  endpoint_public_access: boolean;
  endpoint_private_access: boolean;
}

export interface DiscoveryRDSInstance {
  db_identifier: string;
  db_class: string;
  engine: string;
  engine_version: string;
  status: string;
  multi_az: boolean;
  endpoint_address: string;
  endpoint_port: number;
  publicly_accessible: boolean;
  storage_encrypted: boolean;
}

export interface DiscoveryLoadBalancer {
  name: string;
  type: string;
  scheme: string;
  state: string;
  dns_name: string;
  vpc_id: string;
}

export interface DiscoveryS3Bucket {
  name: string;
  created_at: string;
  region: string | null;
}

export interface DiscoveryIAMRole {
  role_name: string;
  role_arn: string;
  path: string;
  description: string;
}

export interface DiscoveryResult {
  account_id: string;
  region: string;
  discovered_at: string;
  vpcs: DiscoveryVpc[];
  subnets: DiscoverySubnet[];
  route_tables: unknown[];
  internet_gateways: unknown[];
  nat_gateways: unknown[];
  security_groups: DiscoverySecurityGroup[];
  ec2_instances: DiscoveryEC2Instance[];
  load_balancers: DiscoveryLoadBalancer[];
  eks_clusters: DiscoveryEKSCluster[];
  rds_instances: DiscoveryRDSInstance[];
  s3_buckets: DiscoveryS3Bucket[];
  ecr_repositories: unknown[];
  iam_roles: DiscoveryIAMRole[];
  summary: DiscoverySummary;
}

export interface DiscoveryResponse {
  status: 'SUCCESS' | 'FAILED';
  connection_id: string;
  discovered_at: string | null;
  result: DiscoveryResult;
  /** Set when the production readiness check that runs with discovery failed. */
  readiness_error?: string | null;
}

export interface DiscoverySummaryResponse {
  status: 'SUCCESS';
  connection_id: string;
  account_id: string;
  region: string;
  discovered_at: string | null;
  summary: DiscoverySummary;
}

/** Trigger a full read-only AWS infrastructure discovery scan. */
export async function runAWSDiscovery(connectionId: string): Promise<DiscoveryResponse> {
  return request<DiscoveryResponse>(
    `/api/cloud/aws/${encodeURIComponent(connectionId)}/discover`,
    { method: 'POST' },
  );
}

/** Fetch the last cached discovery result (no AWS calls). */
export async function getAWSDiscoveryResult(connectionId: string): Promise<DiscoveryResponse> {
  return request<DiscoveryResponse>(
    `/api/cloud/aws/${encodeURIComponent(connectionId)}/discover`,
  );
}

/** Fetch only the lightweight summary counts from the last discovery. */
export async function getAWSDiscoverySummary(connectionId: string): Promise<DiscoverySummaryResponse> {
  return request<DiscoverySummaryResponse>(
    `/api/cloud/aws/${encodeURIComponent(connectionId)}/discover/summary`,
  );
}

// ── AWS production readiness + requests filed with AWS ───────────────────────

export type ReadinessCheckStatus = 'ok' | 'warning' | 'action_needed' | 'in_progress' | 'unknown';

export type ReadinessOverall = 'not_checked' | 'ready' | 'ready_with_warnings' | 'waiting_on_aws' | 'blocked';

export type AWSRequestStatus =
  | 'submitted' | 'pending' | 'case_opened' | 'action_required' | 'awaiting_user'
  | 'approved' | 'resolved' | 'denied' | 'failed' | 'closed';

export interface ReadinessQuota {
  service_code: string;
  quota_code: string;
  name: string;
  value: number;
  /** null when usage does not apply (e.g. Lambda concurrency) or could not be read */
  usage: number | null;
  needed: number;
  available: number;
  recommended: number | null;
  adjustable: boolean;
  console_url: string;
  pending_aws_request: { id: string; status: string; desired_value: number | null; case_id: string | null } | null;
}

export interface ReadinessFixInput {
  name: string;
  label: string;
  value: string;
  required?: boolean;
  multiline?: boolean;
  placeholder?: string;
  options?: string[];
}

export interface ReadinessFix {
  type: 'quota_increase' | 'support_case' | 'ses_production' | 'auto_fix' | 'manual';
  label: string;
  description: string;
  desired_value?: number;
  /** support_case only: "support_api" files it for you, "console" means you paste it into AWS. */
  channel?: 'support_api' | 'console';
  /** Editable text sent with the request (support case subject/body, SES website/use case). */
  inputs?: ReadinessFixInput[];
}

export interface ReadinessCheck {
  key: string;
  title: string;
  category: string;
  why: string;
  status: ReadinessCheckStatus;
  summary: string;
  detail: string;
  /** Terraform resources that need this (e.g. aws_ecs_service.api). */
  used_by: string[];
  /** How the requirement was computed (task sizes, instance counts…). */
  notes: string[];
  quota: ReadinessQuota | null;
  fix: ReadinessFix | null;
  request: AWSServiceRequest | null;
}

export interface ReadinessService {
  key: string;
  label: string;
  resource_count: number;
  resources: string[];
  /** Offered in the account's region; null = global service or not checked. */
  available: boolean | null;
}

export interface ReadinessTarget {
  kind: 'project' | 'baseline';
  project_id: string | null;
  project_name: string | null;
  terraform_source: 'deployment_plan' | 'project_analysis' | 'baseline';
  profile: InfraProfile;
  profile_label: string;
  resource_count: number;
}

export interface Readiness {
  target: ReadinessTarget;
  checked_at: string | null;
  account_id: string | null;
  region: string | null;
  /** true: Business support or higher (cases filed via API); false: Basic plan; null: unknown. */
  support_api: boolean | null;
  overall: ReadinessOverall;
  counts: Record<ReadinessCheckStatus, number>;
  checks: ReadinessCheck[];
  services: ReadinessService[];
  /** Parts of the Terraform that could not be read exactly. */
  assumptions: string[];
}

/** A workspace project whose deployment can be checked against this account. */
export interface ReadinessProjectOption {
  project_id: string;
  project_name: string;
  infra_profile: InfraProfile;
  terraform_source: 'deployment_plan' | 'project_analysis' | 'none';
  resource_count: number;
  services: string[];
  updated_at: string | null;
}

/** What to check: a project's Terraform, or a profile baseline when no project is chosen. */
export type ReadinessSelector = { projectId: string } | { profile: InfraProfile };

export interface AWSCaseMessage {
  at: string;
  from: string;
  from_aws: boolean;
  body: string;
}

export interface AWSRequestEvent {
  at: string;
  status: AWSRequestStatus;
  message: string;
}

export interface AWSServiceRequest {
  id: string;
  cloud_account_id: string;
  requirement_key: string;
  kind: 'quota_increase' | 'support_case' | 'ses_production' | 'auto_fix';
  channel: 'service_quotas' | 'support_api' | 'console' | 'ses_api' | 'direct';
  title: string;
  status: AWSRequestStatus;
  is_open: boolean;
  needs_user: boolean;
  aws_status: string | null;
  region: string | null;
  quota_name: string | null;
  current_value: number | null;
  desired_value: number | null;
  aws_request_id: string | null;
  aws_case_id: string | null;
  display_case_id: string | null;
  case_url: string | null;
  create_case_url: string | null;
  subject: string | null;
  body: string | null;
  communications: AWSCaseMessage[];
  events: AWSRequestEvent[];
  error: string | null;
  created_at: string | null;
  updated_at: string | null;
  last_checked_at: string | null;
  resolved_at: string | null;
  /** Only on /requests/attention */
  aws_account_id?: string;
}

const awsPath = (connectionId: string) => `/api/cloud/aws/${encodeURIComponent(connectionId)}`;
const jsonPost = (body: unknown): RequestInit => ({
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body),
});

const readinessQuery = (target: ReadinessSelector) =>
  'projectId' in target ? `project_id=${encodeURIComponent(target.projectId)}` : `profile=${target.profile}`;

/** Projects in the workspace whose deployment can be checked against this account. */
export async function listReadinessTargets(connectionId: string): Promise<ReadinessProjectOption[]> {
  return request<ReadinessProjectOption[]>(`${awsPath(connectionId)}/readiness/targets`);
}

/** Readiness of a project's deployment (or a baseline) from stored facts — no AWS calls. */
export async function getAWSReadiness(connectionId: string, target: ReadinessSelector) {
  return request<{ status: 'SUCCESS' | 'NOT_RUN'; readiness: Readiness }>(
    `${awsPath(connectionId)}/readiness?${readinessQuery(target)}`,
  );
}

/** Fetch from AWS everything the target's Terraform needs, then evaluate. */
export async function runAWSReadiness(connectionId: string, target: ReadinessSelector) {
  return request<{ status: 'SUCCESS'; readiness: Readiness }>(
    `${awsPath(connectionId)}/readiness?${readinessQuery(target)}`,
    { method: 'POST' },
  );
}

export async function listAWSRequests(connectionId: string): Promise<AWSServiceRequest[]> {
  return request<AWSServiceRequest[]>(`${awsPath(connectionId)}/requests`);
}

/** File a fix the user confirmed (quota increase, support case, or direct fix). */
export async function fileAWSRequest(
  connectionId: string,
  body: {
    requirement_key: string;
    project_id?: string;
    profile?: InfraProfile;
    desired_value?: number;
    inputs?: Record<string, string>;
  },
): Promise<AWSServiceRequest> {
  return request<AWSServiceRequest>(`${awsPath(connectionId)}/requests`, jsonPost(body));
}

/** Ask AWS for updates on this account's open requests now. */
export async function refreshAWSRequests(connectionId: string): Promise<AWSServiceRequest[]> {
  return request<AWSServiceRequest[]>(`${awsPath(connectionId)}/requests/refresh`, { method: 'POST' });
}

/** Requests across all accounts that are waiting on the user. */
export async function listAWSRequestsNeedingAttention(): Promise<AWSServiceRequest[]> {
  return request<AWSServiceRequest[]>('/api/cloud/aws/requests/attention');
}

export async function replyToAWSRequest(requestId: string, message: string): Promise<AWSServiceRequest> {
  return request<AWSServiceRequest>(
    `/api/cloud/aws/requests/${encodeURIComponent(requestId)}/reply`, jsonPost({ message }),
  );
}

/** Record the case ID of a case the user filed in the AWS console. */
export async function recordAWSConsoleCase(requestId: string, caseId: string): Promise<AWSServiceRequest> {
  return request<AWSServiceRequest>(
    `/api/cloud/aws/requests/${encodeURIComponent(requestId)}/case`, jsonPost({ case_id: caseId }),
  );
}

export async function closeAWSRequest(requestId: string, resolved: boolean): Promise<AWSServiceRequest> {
  return request<AWSServiceRequest>(
    `/api/cloud/aws/requests/${encodeURIComponent(requestId)}/close`, jsonPost({ resolved }),
  );
}

// ── CI/CD (GitHub Actions continuous deployment) ──────────────────────────

export interface GitHubConnectionInfo {
  connected: boolean;
  login?: string;
  token_hint?: string;
  scopes?: string | null;
  connected_at?: string | null;
}

export type CIPipelineStatus =
  | 'generating' | 'generated' | 'setting_up' | 'role_ready' | 'pr_open' | 'active' | 'failed';

export interface CIWarning { level: 'info' | 'warning'; message: string }

export interface CITarget {
  component: string;
  kind: string;
  details: Record<string, string | null>;
  llm: boolean;
  deployable: boolean;
  error?: string | null;
}

export interface CIEvent { at: string; kind: string; message: string; url?: string }

export interface CIPipeline {
  id: string;
  project_id: string;
  project_name: string | null;
  source_type: string | null;
  deployment_id: string;
  status: CIPipelineStatus;
  error: string | null;
  repo: string | null;
  branch: string | null;
  workflow_path: string | null;
  workflow_yaml: string | null;
  extra_files: Record<string, string>;
  warnings: CIWarning[];
  targets: CITarget[];
  tests: { runtime: string; dir: string; command: string }[];
  existing_workflows: { path: string; name: string; deploys_to_aws: boolean }[];
  chained_to: string | null;
  repo_can_push: boolean | null;
  role: {
    status: string;
    arn: string | null;
    subject: string | null;
    stale: boolean;
    permissions: string[];
    terraform: string | null;
    ssm: { instance_id: string; status: string; message?: string }[] | null;
    name: string | null;
  };
  pr: { url: string; number: number; state: string; branch: string } | null;
  events: CIEvent[];
  created_at: string | null;
  updated_at: string | null;
}

export interface DeploymentCI {
  deployment_status: string | null;
  eligible: boolean;
  needs_generation: boolean;
  reason: string | null;
  suggested_repo: string | null;
  source_type: string | null;
  github: { connected: boolean; login: string | null };
  pipeline: CIPipeline | null;
}

export interface CIRun {
  id: number;
  run_number: number;
  status: string;
  conclusion: string | null;
  event: string;
  branch: string;
  sha: string;
  commit_message: string;
  author: string | null;
  started_at: string | null;
  updated_at: string | null;
  url: string;
  duration_seconds: number | null;
  failed_jobs?: { job: string; step: string | null; url: string }[];
  // present on /api/cicd/runs
  pipeline_id?: string;
  project_name?: string | null;
  deployment_id?: string;
  repo?: string;
}

const jsonBody = (method: string, body: unknown): RequestInit => ({
  method,
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body),
});

export async function getGitHubConnection(): Promise<GitHubConnectionInfo> {
  return request<GitHubConnectionInfo>('/api/cicd/github');
}

export async function connectGitHub(token: string): Promise<GitHubConnectionInfo> {
  return request<GitHubConnectionInfo>('/api/cicd/github', jsonBody('PUT', { token }));
}

export async function disconnectGitHub(): Promise<GitHubConnectionInfo> {
  return request<GitHubConnectionInfo>('/api/cicd/github', { method: 'DELETE' });
}

export async function listCIPipelines(projectId?: string): Promise<CIPipeline[]> {
  const q = projectId ? `?project_id=${encodeURIComponent(projectId)}` : '';
  return request<CIPipeline[]>(`/api/cicd/pipelines${q}`);
}

export async function getDeploymentCI(deploymentId: string): Promise<DeploymentCI> {
  return request<DeploymentCI>(`/api/cicd/deployments/${encodeURIComponent(deploymentId)}`);
}

export async function generateCIPipeline(
  deploymentId: string, body: { repo?: string; branch?: string } = {},
): Promise<{ queued: boolean }> {
  return request(`/api/cicd/deployments/${encodeURIComponent(deploymentId)}/generate`, jsonBody('POST', body));
}

export async function setupCIPipeline(
  pipelineId: string, body: { create_role: boolean; open_pr: boolean },
): Promise<{ queued: boolean }> {
  return request(`/api/cicd/pipelines/${encodeURIComponent(pipelineId)}/setup`, jsonBody('POST', body));
}

export async function listCIPipelineRuns(pipelineId: string): Promise<{ runs: CIRun[]; error: string | null }> {
  return request(`/api/cicd/pipelines/${encodeURIComponent(pipelineId)}/runs`);
}

export async function listRecentCIRuns(limit = 20): Promise<CIRun[]> {
  return request<CIRun[]>(`/api/cicd/runs?limit=${limit}`);
}

/** Download the workflow files as a zip (uploaded projects open the PR themselves). */
export async function downloadCIPipeline(pipelineId: string, filename: string): Promise<void> {
  const res = await fetch(`${BASE_URL}/api/cicd/pipelines/${encodeURIComponent(pipelineId)}/download`, {
    headers: getAuthHeaders(),
  });
  if (!res.ok) throw new ApiError(`Download failed (${res.status})`, res.status);
  const url = URL.createObjectURL(await res.blob());
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}
