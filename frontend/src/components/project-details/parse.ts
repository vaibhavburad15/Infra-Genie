/**
 * Turns the AI-written artifacts of a project into data the detail views can
 * show. The text may be JSON, YAML, Markdown or plain prose, so every parser
 * returns null/[] when it does not recognise the shape and the view falls back
 * to the original text. Nothing here invents or corrects values.
 */

export type Json = null | boolean | number | string | Json[] | { [key: string]: Json };
export type JsonObject = { [key: string]: Json };

export const isObject = (v: unknown): v is JsonObject => !!v && typeof v === 'object' && !Array.isArray(v);

export function asText(value: unknown): string {
  if (value == null) return '';
  return typeof value === 'string' ? value : JSON.stringify(value, null, 2);
}

/** Reason an agent gave no output, or null when there is real content. */
export function unavailableReason(value: unknown): string | null {
  const m = typeof value === 'string' ? value.trim().match(/^\[Unavailable\s*-\s*([\s\S]*?)\]?$/) : null;
  return m ? m[1].trim() : null;
}

/** Removes one code fence wrapped around the whole text. */
export function stripFence(text: string): string {
  const m = text.trim().match(/^```[\w.-]*[ \t]*\r?\n([\s\S]*?)\r?\n?```$/);
  return m && !m[1].includes('\n```') ? m[1] : text.trim();
}

/** JSON object held by the value, accepted only when it is the whole text. */
export function toObject(value: unknown): JsonObject | null {
  if (isObject(value)) return value;
  if (typeof value !== 'string') return null;
  try {
    const parsed: unknown = JSON.parse(stripFence(value));
    return isObject(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

const ACRONYMS: Record<string, string> = {
  rbac: 'RBAC', api: 'API', cpu: 'CPU', vpc: 'VPC', iam: 'IAM', usd: 'USD', tls: 'TLS', ssl: 'SSL', http: 'HTTP',
  https: 'HTTPS', cdn: 'CDN', nat: 'NAT', ecs: 'ECS', ecr: 'ECR', rds: 'RDS', s3: 'S3', db: 'DB', url: 'URL',
  id: 'ID', aws: 'AWS', alb: 'ALB', ip: 'IP', dns: 'DNS', sql: 'SQL', ci: 'CI', cd: 'CD', ec2: 'EC2', eks: 'EKS',
};

/** `network_policies` → "Network policies" */
export function humanize(key: string): string {
  const words = key.replace(/([a-z])([A-Z])/g, '$1 $2').split(/[\s_-]+/).filter(Boolean);
  return words
    .map((w, i) => ACRONYMS[w.toLowerCase()] ?? (i === 0 ? w[0].toUpperCase() + w.slice(1) : w))
    .join(' ');
}

// ── Named files ("=== Dockerfile ===") ───────────────────────────────────────

export interface NamedFile { name: string; content: string }

export function splitNamedFiles(text: string, fallbackName: string): NamedFile[] {
  const source = stripFence(text);
  const parts = source.split(/^={3,}[ \t]*(.+?)[ \t]*={3,}[ \t]*$/m);
  const files: NamedFile[] = [];
  if (parts[0].trim()) files.push({ name: parts.length > 1 ? 'Notes' : fallbackName, content: stripFence(parts[0]) });
  for (let i = 1; i < parts.length; i += 2) {
    const content = stripFence(parts[i + 1] ?? '');
    if (content) files.push({ name: parts[i], content });
  }
  return files;
}

export interface DockerfileFacts {
  baseImage?: string;
  stages: number;
  ports: string[];
  user?: string;
  healthcheck: boolean;
}

export function dockerfileFacts(content: string): DockerfileFacts {
  const lines = content.replace(/\\\r?\n/g, ' ').split(/\r?\n/).map((l) => l.trim());
  const froms = lines.flatMap((l, i) => (/^FROM\s/i.test(l) ? [i] : []));
  // Only the last stage ends up in the image that runs.
  const last = lines.slice(froms[froms.length - 1] ?? 0);
  const arg = (name: string) =>
    last.filter((l) => new RegExp(`^${name}\\s`, 'i').test(l)).map((l) => l.slice(name.length).trim());
  const health = arg('HEALTHCHECK').pop();
  return {
    baseImage: arg('FROM')[0]?.replace(/^--\S+\s+/, '').split(/\s+/)[0],
    stages: froms.length,
    ports: [...new Set(arg('EXPOSE').flatMap((v) => v.split(/\s+/)))],
    user: arg('USER').pop(),
    healthcheck: !!health && !/^NONE\b/i.test(health),
  };
}

export interface ComposeService { name: string; image?: string; ports: string[] }

export function composeServices(content: string): ComposeService[] {
  const services: ComposeService[] = [];
  let inServices = false;
  let indent = 0;
  let inPorts = false;
  for (const line of content.split(/\r?\n/)) {
    if (!line.trim() || /^\s*#/.test(line)) continue;
    const depth = line.length - line.trimStart().length;
    if (depth === 0) { inServices = /^services:\s*$/.test(line); indent = 0; continue; }
    if (!inServices) continue;
    if (!indent) indent = depth;
    const body = line.trim();
    if (depth === indent) {
      const name = body.match(/^["']?([\w.-]+)["']?:/)?.[1];
      if (name) services.push({ name, ports: [] });
      inPorts = false;
      continue;
    }
    const current = services[services.length - 1];
    if (!current) continue;
    const port = body.match(/^-\s*["']?([\d.:]+(?:\/\w+)?)["']?\s*$/)?.[1];
    if (inPorts && port) { current.ports.push(port); continue; }
    inPorts = /^ports:\s*$/.test(body);
    const image = body.match(/^image:\s*["']?([^"'\s]+)/)?.[1];
    if (image) current.image = image;
  }
  return services;
}

// ── Terraform ────────────────────────────────────────────────────────────────

export type ResourceGroup = 'compute' | 'network' | 'data' | 'delivery' | 'security' | 'monitoring' | 'other';

export interface TerraformResource {
  type: string;
  name: string;
  label: string;
  group: ResourceGroup;
  purpose?: string;
}

/** Longest matching prefix wins, so specific entries override general ones. */
const RESOURCE_LABELS: [prefix: string, label: string, group: ResourceGroup][] = [
  ['aws_ecs_cluster', 'Container cluster (ECS)', 'compute'],
  ['aws_ecs_service', 'Running service (ECS)', 'compute'],
  ['aws_ecs_task_definition', 'Container definition (ECS)', 'compute'],
  ['aws_ecr_repository', 'Container image storage (ECR)', 'compute'],
  ['aws_ecr_lifecycle_policy', 'Image clean-up rule (ECR)', 'compute'],
  ['aws_appautoscaling', 'Automatic scaling', 'compute'],
  ['aws_autoscaling', 'Automatic scaling', 'compute'],
  ['aws_instance', 'Virtual server (EC2)', 'compute'],
  ['aws_lambda', 'Serverless function (Lambda)', 'compute'],
  ['aws_eks', 'Kubernetes cluster (EKS)', 'compute'],
  ['aws_vpc', 'Private network (VPC)', 'network'],
  ['aws_vpc_endpoint', 'Private AWS connection', 'network'],
  ['aws_subnet', 'Network segment (subnet)', 'network'],
  ['aws_internet_gateway', 'Internet gateway', 'network'],
  ['aws_nat_gateway', 'Outbound internet access (NAT)', 'network'],
  ['aws_eip', 'Fixed public IP address', 'network'],
  ['aws_route', 'Network routing', 'network'],
  ['aws_route53', 'Domain name (Route 53)', 'delivery'],
  ['aws_lb', 'Load balancer', 'delivery'],
  ['aws_lb_listener', 'Load balancer listener', 'delivery'],
  ['aws_lb_target_group', 'Load balancer target', 'delivery'],
  ['aws_cloudfront', 'Content delivery setting (CloudFront)', 'delivery'],
  ['aws_cloudfront_distribution', 'Content delivery network (CloudFront)', 'delivery'],
  ['aws_db_instance', 'Managed database (RDS)', 'data'],
  ['aws_db', 'Database setting (RDS)', 'data'],
  ['aws_rds', 'Managed database (RDS)', 'data'],
  ['aws_docdb', 'Database setting (DocumentDB)', 'data'],
  ['aws_docdb_cluster', 'MongoDB-compatible database (DocumentDB)', 'data'],
  ['aws_docdb_cluster_instance', 'Database server (DocumentDB)', 'data'],
  ['aws_docdb_cluster_parameter_group', 'Database setting (DocumentDB)', 'data'],
  ['aws_dynamodb', 'NoSQL table (DynamoDB)', 'data'],
  ['aws_elasticache', 'In-memory cache (ElastiCache)', 'data'],
  ['aws_elasticache_subnet_group', 'Cache setting (ElastiCache)', 'data'],
  ['aws_s3_bucket', 'File storage setting (S3)', 'data'],
  ['aws_sqs', 'Message queue (SQS)', 'data'],
  ['aws_security_group', 'Firewall rules (security group)', 'security'],
  ['aws_iam', 'Access permissions (IAM)', 'security'],
  ['aws_key_pair', 'SSH key', 'security'],
  ['aws_secretsmanager', 'Stored secret', 'security'],
  ['aws_ssm_parameter', 'Stored setting', 'security'],
  ['aws_kms', 'Encryption key (KMS)', 'security'],
  ['aws_acm', 'HTTPS certificate', 'security'],
  ['aws_cloudwatch_log_group', 'Application logs (CloudWatch)', 'monitoring'],
  ['aws_cloudwatch', 'Monitoring (CloudWatch)', 'monitoring'],
  ['aws_cloudwatch_metric_alarm', 'Alarm (CloudWatch)', 'monitoring'],
  ['aws_sns', 'Notifications (SNS)', 'monitoring'],
];

export function describeResource(type: string): { label: string; group: ResourceGroup } {
  if (type === 'aws_s3_bucket') return { label: 'File storage (S3)', group: 'data' };
  let best: (typeof RESOURCE_LABELS)[number] | undefined;
  for (const entry of RESOURCE_LABELS) {
    const matches = type === entry[0] || type.startsWith(`${entry[0]}_`);
    if (matches && (!best || entry[0].length > best[0].length)) best = entry;
  }
  return best ? { label: best[1], group: best[2] } : { label: humanize(type.replace(/^aws_/, '')), group: 'other' };
}

export interface TerraformView { files: NamedFile[]; resources: TerraformResource[]; error?: string }

export function parseTerraform(value: unknown): TerraformView {
  const obj = toObject(value);
  const files: NamedFile[] = [];
  if (obj && isObject(obj.files)) {
    for (const [name, content] of Object.entries(obj.files)) {
      if (typeof content === 'string' && content.trim()) files.push({ name, content: content.trim() });
    }
  } else if (obj && typeof obj.terraform === 'string') {
    files.push({ name: 'main.tf', content: stripFence(obj.terraform) });
  } else if (!obj && typeof value === 'string' && value.trim()) {
    files.push(...splitNamedFiles(value, 'main.tf'));
  }

  const purposes = new Map<string, string>();
  const specs = obj && Array.isArray(obj.resource_specifications) ? obj.resource_specifications.filter(isObject) : [];
  for (const s of specs) {
    if (typeof s.purpose === 'string') purposes.set(`${s.type}.${s.name}`, s.purpose);
  }
  const resources: TerraformResource[] = [];
  const add = (type: string, name: string) => {
    if (resources.some((r) => r.type === type && r.name === name)) return;
    resources.push({ type, name, ...describeResource(type), purpose: purposes.get(`${type}.${name}`) });
  };
  // The files are what gets planned; the specification only adds the reasons.
  for (const f of files) {
    for (const m of f.content.matchAll(/^[ \t]*resource[ \t]+"([^"]+)"[ \t]+"([^"]+)"/gm)) add(m[1], m[2]);
  }
  if (!resources.length) {
    for (const s of specs) if (typeof s.type === 'string') add(s.type, String(s.name ?? ''));
  }
  const error = obj && typeof obj.generation_error === 'string' ? obj.generation_error : undefined;
  return { files, resources, error };
}

// ── Kubernetes ───────────────────────────────────────────────────────────────

export interface K8sDoc { kind: string; name: string; content: string; facts: [label: string, value: string][] }

export function parseKubernetes(text: string): K8sDoc[] {
  return stripFence(text).split(/^---[ \t]*$/m).map((c) => c.trim()).flatMap((content) => {
    const kind = content.match(/^kind:\s*["']?(\w+)/m)?.[1];
    if (!kind) return [];
    const metadata = content.match(/^metadata:[ \t]*\r?\n((?:[ \t]+.*(?:\r?\n|$))+)/m)?.[1] ?? '';
    const name = metadata.match(/^\s+name:\s*["']?([^"'\s]+)/m)?.[1] ?? '';
    const pick = (key: string) => content.match(new RegExp(`^[\\s-]*${key}:\\s*["']?([^"'\\s#]+)`, 'm'))?.[1];
    const facts: [string, string][] = [];
    const fact = (label: string, value?: string) => { if (value) facts.push([label, value]); };
    if (/^(Deployment|StatefulSet|DaemonSet)$/.test(kind)) {
      fact('Copies running', pick('replicas'));
      fact('Image', pick('image'));
      fact('Port', pick('containerPort'));
      const probes = (['liveness', 'readiness', 'startup'] as const).filter((p) => content.includes(`${p}Probe:`));
      fact('Health checks', probes.join(', '));
      const limits = content.match(/^([ \t]*)limits:[ \t]*\r?\n((?:\1[ \t]+.*(?:\r?\n|$))+)/m)?.[2];
      const limit = (key: string) => limits?.match(new RegExp(`${key}:\\s*["']?([^"'\\s]+)`))?.[1];
      fact('Memory limit', limit('memory'));
      fact('CPU limit', limit('cpu'));
    } else if (kind === 'Service') {
      fact('Port', content.match(/^[\s-]*port:\s*(\d+)/m)?.[1]);
      fact('Forwards to', pick('targetPort'));
      fact('Access', pick('type') ?? 'ClusterIP');
    } else if (kind === 'Ingress') {
      fact('Address', pick('host'));
      fact('Path', pick('path'));
    } else if (kind === 'HorizontalPodAutoscaler') {
      fact('Minimum copies', pick('minReplicas'));
      fact('Maximum copies', pick('maxReplicas'));
    }
    return [{ kind, name, content, facts }];
  });
}

// ── Monitoring ───────────────────────────────────────────────────────────────

export interface AlertRule { name: string; expr?: string; wait?: string; severity?: string; summary?: string; description?: string }
export interface ScrapeTarget { name: string; targets: string[]; path?: string; interval?: string }
export interface MonitoringView { alerts: AlertRule[]; targets: ScrapeTarget[]; rest: JsonObject }

const str = (v: Json | undefined) => (typeof v === 'string' || typeof v === 'number' ? String(v) : undefined);

function alertFromJson(o: JsonObject): AlertRule | null {
  const name = str(o.alert) ?? str(o.name);
  if (!name) return null;
  const labels = isObject(o.labels) ? o.labels : {};
  const notes = isObject(o.annotations) ? o.annotations : {};
  return {
    name, expr: str(o.expr), wait: str(o.for), severity: str(labels.severity) ?? str(o.severity),
    summary: str(notes.summary) ?? str(o.summary), description: str(notes.description) ?? str(o.description),
  };
}

function targetFromJson(o: JsonObject): ScrapeTarget | null {
  const name = str(o.job_name);
  if (!name) return null;
  const configs = Array.isArray(o.static_configs) ? o.static_configs.filter(isObject) : [];
  const targets = configs.flatMap((c) => (Array.isArray(c.targets) ? c.targets.map(String) : []));
  return { name, targets, path: str(o.metrics_path), interval: str(o.scrape_interval) };
}

/** Collects alert rules and scrape jobs wherever they are nested. */
function monitoringFromJson(root: JsonObject): MonitoringView {
  const view: MonitoringView = { alerts: [], targets: [], rest: {} };
  const visit = (v: Json): boolean => {
    if (Array.isArray(v)) return v.length > 0 && v.map(visit).every(Boolean);
    if (!isObject(v)) return false;
    if ('alert' in v || ('expr' in v && 'name' in v)) {
      const alert = alertFromJson(v);
      if (alert) view.alerts.push(alert);
      return !!alert;
    }
    if ('job_name' in v) {
      const target = targetFromJson(v);
      if (target) view.targets.push(target);
      return !!target;
    }
    const nested = Object.values(v).filter((x) => x && typeof x === 'object');
    return nested.length > 0 && nested.map(visit).every(Boolean);
  };
  for (const [key, value] of Object.entries(root)) if (!visit(value)) view.rest[key] = value;
  return view;
}

/** Reads the few Prometheus fields we show; the full file stays available. */
function monitoringFromYaml(text: string): MonitoringView {
  const view: MonitoringView = { alerts: [], targets: [], rest: {} };
  const lines = text.split(/\r?\n/);
  const clean = (v: string) => v.trim().replace(/^(["'])([\s\S]*)\1$/, '$2');
  let alert: AlertRule | null = null;
  let job: ScrapeTarget | null = null;
  let inTargets = false;
  for (let i = 0; i < lines.length; i++) {
    const m = lines[i].match(/^\s*(?:- )?\s*(\w+):(?:\s+(.*))?$/);
    if (!m) {
      const item = lines[i].match(/^\s*-\s*(.+)$/)?.[1];
      if (job && inTargets && item) job.targets.push(clean(item));
      continue;
    }
    const key = m[1];
    let value = clean((m[2] ?? '').replace(/\s+#.*$/, ''));
    inTargets = false;
    if (/^[|>][+-]?$/.test(value)) {
      const block: string[] = [];
      while (i + 1 < lines.length && (!lines[i + 1].trim() || lines[i + 1].search(/\S/) > lines[i].search(/\S/))) {
        // A list item's keys line up two columns in from its dash.
        if (/^\s*-\s/.test(lines[i]) && lines[i + 1].trim() && lines[i + 1].search(/\S/) <= lines[i].search(/\S/) + 2) break;
        block.push(lines[++i].trim());
      }
      value = block.join(' ').trim();
    }
    if (key === 'alert') { alert = { name: value }; job = null; view.alerts.push(alert); }
    else if (key === 'job_name') { job = { name: value, targets: [] }; alert = null; view.targets.push(job); }
    else if (alert && key === 'expr') alert.expr = value;
    else if (alert && key === 'for') alert.wait = value;
    else if (alert && (key === 'severity' || key === 'summary' || key === 'description')) alert[key] = value;
    else if (job && key === 'metrics_path') job.path = value;
    else if (job && key === 'scrape_interval') job.interval = value;
    else if (job && key === 'targets') {
      if (value) job.targets.push(...value.replace(/^\[|\]$/g, '').split(',').map(clean).filter(Boolean));
      else inTargets = true;
    }
  }
  return view;
}

export function parseMonitoring(value: unknown): MonitoringView | null {
  const obj = toObject(value);
  const view = obj ? monitoringFromJson(obj) : typeof value === 'string' ? monitoringFromYaml(value) : null;
  return view && (view.alerts.length || view.targets.length || Object.keys(view.rest).length) ? view : null;
}

/** "5m" → "5 minutes" */
export function readableDuration(value: string): string {
  const m = value.match(/^(\d+)(s|m|h|d)$/);
  if (!m) return value;
  const unit = { s: 'second', m: 'minute', h: 'hour', d: 'day' }[m[2] as 's' | 'm' | 'h' | 'd'];
  return `${m[1]} ${unit}${m[1] === '1' ? '' : 's'}`;
}

// ── Cost ─────────────────────────────────────────────────────────────────────

export interface CostRow { label: string; amounts: Record<string, number> }
export interface CostView { columns: string[]; rows: CostRow[]; total?: number; totalColumn?: string; rest: JsonObject }

const ENVIRONMENT = /^(dev|development|test|testing|qa|stag|staging|prod|production)$/i;
const COST_KEY = /(^|_)(total|cost|monthly|price|usd|amount)(_|$)/i;
/** Numbers that describe a resource or a saving, not something you pay. */
const NOT_A_COST = /count|hours|size|quantity|replica|percent|saving|discount|vcpu|(^|_)(gb|tb|cpu|memory|instances|nodes|users|requests)(_|$)/i;

function money(v: Json | undefined): number | null {
  if (typeof v === 'number') return Number.isFinite(v) ? v : null;
  if (typeof v !== 'string') return null;
  const m = v.trim().match(/^(?:US)?\$?\s*(\d[\d,]*(?:\.\d+)?)\s*(?:USD)?\s*(?:\/|per )?\s*(?:mo|month|monthly)?\.?$/i);
  return m ? Number(m[1].replace(/,/g, '')) : null;
}

export const MONTHLY = 'Monthly cost';

export function parseCost(value: unknown): CostView | null {
  const obj = toObject(value);
  return obj ? costFromObject(obj) : null;
}

function costFromObject(obj: JsonObject): CostView | null {
  const view: CostView = { columns: [], rows: [], rest: {} };
  for (const [key, v] of Object.entries(obj)) {
    const amount = money(v);
    if (amount !== null && !NOT_A_COST.test(key)) {
      if (!/total/i.test(key)) view.rows.push({ label: humanize(key), amounts: { [MONTHLY]: amount } });
      else if (view.total === undefined) view.total = amount;
      else view.rest[key] = v;
      continue;
    }
    if (isObject(v)) {
      const entries = Object.entries(v).map(([k, x]) => [k, money(x)] as const);
      const priced = entries.filter((e): e is readonly [string, number] => e[1] !== null);
      if (priced.length === entries.length && priced.length && priced.every(([k]) => ENVIRONMENT.test(k))) {
        const amounts = Object.fromEntries(priced.map(([k, n]) => [humanize(k), n]));
        if (/total/i.test(key)) view.rest[key] = v;
        else view.rows.push({ label: humanize(key), amounts });
        continue;
      }
      // One explicit price next to details such as instance type or hours.
      const costs = priced.filter(([k]) => COST_KEY.test(k) && !NOT_A_COST.test(k));
      if (costs.length === 1) {
        view.rows.push({ label: humanize(key), amounts: { [MONTHLY]: costs[0][1] } });
        if (entries.length > 1) view.rest[key] = v;
        continue;
      }
    }
    view.rest[key] = v;
  }
  view.columns = [...new Set(view.rows.flatMap((r) => Object.keys(r.amounts)))];
  if (!view.rows.length) {
    // The whole estimate may be wrapped: {"monthly_costs": {...}, "recommendations": [...]}
    for (const [key, v] of Object.entries(obj)) {
      const inner = isObject(v) && /cost|estimate|monthly|breakdown/i.test(key) && !NOT_A_COST.test(key) ? costFromObject(v) : null;
      if (inner?.rows.length) {
        const { [key]: _, ...others } = view.rest;
        return { ...inner, total: inner.total ?? view.total, rest: { ...inner.rest, ...others } };
      }
    }
    return null;
  }
  if (view.total !== undefined) {
    view.totalColumn = view.columns.find((c) => Math.abs(columnTotal(view, c) - view.total!) < 1);
  }
  return view;
}

export const columnTotal = (view: CostView, column: string) =>
  view.rows.reduce((sum, r) => sum + (r.amounts[column] ?? 0), 0);

export const formatUsd = (n: number) =>
  n.toLocaleString('en-US', { style: 'currency', currency: 'USD', minimumFractionDigits: Number.isInteger(n) ? 0 : 2, maximumFractionDigits: 2 });
