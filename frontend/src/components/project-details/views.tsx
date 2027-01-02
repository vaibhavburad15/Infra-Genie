/** One readable view per AI artifact shown in the project details drawer. */
import {
  Activity, AlertTriangle, Archive, Box, Code, Cpu, Database, Globe, HardDrive, KeyRound, Layers, Lock,
  Monitor, Network, Server, Shield, Smartphone, Sparkles, Zap, type LucideIcon,
} from 'lucide-react';
import TechLogo, { findTechLogo } from '@/components/TechLogo';
import { CostIcon, PrometheusIcon, ServicesIcon, TerraformIcon, type IconComponent } from '@/components/BrandIcons';
import type { DeploymentPlan, DiscoveredApp, ProjectAnalysis, StaticAnalysisData } from '@/api';
import {
  asText, columnTotal, composeServices, dockerfileFacts, formatUsd, humanize, MONTHLY, parseCost, parseKubernetes,
  parseMonitoring, parseTerraform, readableDuration, splitNamedFiles, stripFence, toObject,
  type CostView, type Json, type ResourceGroup,
} from './parse';
import { Block, BulletList, CodeBlock, Disclosure, Facts, FileViewer, IconTile, Markdown, Note, RichText, StructuredValue } from './shared';

const plural = (n: number, one: string, many = `${one}s`) => `${n.toLocaleString()} ${n === 1 ? one : many}`;

/** Text that matched no known structure: Markdown reads well, code stays code. */
function PlainArtifact({ value, name }: { value: unknown; name: string }) {
  const text = asText(value);
  const isCode = typeof value !== 'string' || /^\s*[{[]/.test(stripFence(text)) || /^[\w-]+:\s*$/m.test(stripFence(text).split('\n')[0]);
  return isCode ? <FileViewer files={[{ name, content: stripFence(text) }]} /> : <Markdown text={text} />;
}

/** Menu group color of every section; defined in index.css. */
export type DetailSection = Exclude<keyof DeploymentPlan, 'strategy'> | 'live';

export const SECTION_TONE: Record<DetailSection, string> = {
  analysis: 'tone-blue', discovered_apps: 'tone-blue', architecture: 'tone-blue', live: 'tone-blue',
  docker: 'tone-orange', terraform: 'tone-orange', kubernetes: 'tone-orange', cicd: 'tone-orange',
  monitoring: 'tone-teal', security: 'tone-teal', cost_estimate: 'tone-teal',
};

// ── Overview ─────────────────────────────────────────────────────────────────

export function OverviewView({ description, plan, analysis, stats, onOpen }: {
  description?: string;
  plan?: DeploymentPlan;
  analysis?: ProjectAnalysis;
  stats?: StaticAnalysisData | null;
  onOpen: (section: DetailSection) => void;
}) {
  const summary = stats?.summary;
  const services = plan?.discovered_apps ?? [];
  const resources = plan?.terraform ? parseTerraform(plan.terraform).resources.length : 0;
  const cost = parseCost(plan?.cost_estimate);
  const monthly = cost && headlineCost(cost);
  const alerts = parseMonitoring(plan?.monitoring)?.alerts.length ?? 0;
  const tiles: { section: DetailSection; label: string; value: string; icon: IconComponent }[] = [
    ...(services.length ? [{ section: 'discovered_apps' as const, label: services.length === 1 ? 'Service found' : 'Services found', value: String(services.length), icon: ServicesIcon }] : []),
    ...(resources ? [{ section: 'terraform' as const, label: 'AWS resources planned', value: String(resources), icon: TerraformIcon }] : []),
    ...(alerts ? [{ section: 'monitoring' as const, label: alerts === 1 ? 'Alert suggested' : 'Alerts suggested', value: String(alerts), icon: PrometheusIcon }] : []),
    ...(monthly ? [{ section: 'cost_estimate' as const, label: 'Estimated per month', value: formatUsd(monthly.amount), icon: CostIcon }] : []),
  ];
  const language = summary?.primary_language ?? analysis?.language;
  const framework = summary?.primary_framework ?? analysis?.framework;
  const loc = summary?.total_loc ?? 0;
  const tools: [string, { name: string; version?: string }[] | undefined][] = [
    ['Frameworks', stats?.frameworks], ['Databases', stats?.databases_orms], ['Build tools', stats?.build_tools],
    ['Testing', stats?.tests], ['Code quality', stats?.linters_formatters], ['Cloud SDKs', stats?.cloud_sdks],
  ];
  const usedTools = tools.filter(([, items]) => items?.length);

  if (!language && !summary && !analysis?.notes && !tiles.length) {
    return <p className="py-8 text-center text-sm text-gray-500">No analysis data.</p>;
  }
  return (
    <div className="space-y-7">
      {(description || analysis?.notes) && (
        <div className="grid gap-3 lg:auto-cols-fr lg:grid-flow-col">
          {description && (
            <div className="card p-4">
              <p className="text-[13px] font-semibold text-(--tone)">About this project</p>
              <p className="mt-1.5 text-sm leading-6 text-gray-700">{description}</p>
            </div>
          )}
          {analysis?.notes && (
            <div className="card p-4">
              <p className="flex items-center gap-1.5 text-[13px] font-semibold text-(--tone)"><Sparkles size={14} /> AI summary</p>
              <p className="mt-1.5 text-sm leading-6 text-gray-700"><RichText text={analysis.notes} /></p>
            </div>
          )}
        </div>
      )}
      {tiles.length > 0 && (
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
          {tiles.map(({ section, label, value, icon: Icon }) => (
            <button key={section} type="button" onClick={() => onOpen(section)} className={`${SECTION_TONE[section]} flex flex-col items-start rounded-xl border border-(--tone-line) bg-(--tone-bg) p-3.5 text-left transition-colors hover:border-(--tone-fill)`}>
              <Icon size={22} className="text-(--tone)" />
              <span className="mt-2 block text-2xl font-semibold text-(--tone)">{value}</span>
              <span className="block text-[13px] text-gray-600">{label}</span>
            </button>
          ))}
        </div>
      )}
      <div className="grid items-start gap-7 xl:grid-cols-2">
      <Block title="Your codebase">
        <div className="card p-4">
          <Facts items={[
            ['Main language', language],
            ['Main framework', framework],
            ['Package manager', summary?.package_manager],
            ['Lines of code', loc ? loc.toLocaleString() : undefined],
            ['Files', summary?.total_files?.toLocaleString()],
            ['Test files', summary?.test_files === undefined ? undefined : summary.test_files || 'None found'],
            ['Complexity', analysis?.complexity && humanize(analysis.complexity)],
            ['Dockerfile in repository', stats?.containerization && (stats.containerization.has_dockerfile ? 'Yes' : 'No')],
            ['CI/CD in repository', stats?.ci_cd && (stats.ci_cd.present ? 'Yes' : 'No')],
          ]} />
        </div>
      </Block>
      <div className="space-y-7 empty:hidden">
      {!!stats?.languages?.length && loc > 0 && (
        <Block title="Languages" hint="Share of the lines of code.">
          <div className="space-y-2.5">
            {stats.languages.slice(0, 8).map((l) => {
              const share = (l.loc / loc) * 100;
              return (
                <div key={l.name} className="flex items-center gap-3 text-[13px]" title={`${l.name}: ${plural(l.loc, 'line')} in ${plural(l.files, 'file')}`}>
                  <span className="w-28 shrink-0 truncate font-medium text-gray-700">{l.name}</span>
                  <span className="h-2 flex-1 overflow-hidden rounded bg-gray-100">
                    <span className="block h-full rounded-r bg-(--tone-fill)" style={{ width: `${Math.min(share, 100)}%` }} />
                  </span>
                  <span className="w-12 shrink-0 text-right tabular-nums text-gray-700">{share < 1 ? '<1' : Math.round(share)}%</span>
                  <span className="hidden w-24 shrink-0 text-right text-gray-500 sm:block">{plural(l.files, 'file')}</span>
                </div>
              );
            })}
          </div>
        </Block>
      )}
      {usedTools.length > 0 && (
        <Block title="Technologies detected">
          <dl className="space-y-3">
            {usedTools.map(([label, items]) => (
              <div key={label} className="sm:flex sm:gap-4">
                <dt className="w-32 shrink-0 text-[13px] leading-6 text-gray-500">{label}</dt>
                <dd className="mt-1 flex flex-wrap gap-1.5 sm:mt-0">
                  {items!.map((t) => <span key={t.name} className="badge badge-neutral">{t.name}{t.version && <span className="text-gray-500">{t.version}</span>}</span>)}
                </dd>
              </div>
            ))}
          </dl>
        </Block>
      )}
      </div>
      </div>
      {(!!stats?.entry_points?.length || !!stats?.environment_variables_hint?.length) && (
        <Disclosure title="Technical details">
          <div className="space-y-4 pt-1">
            {!!stats.entry_points?.length && (
              <div>
                <p className="mb-1 text-[13px] font-medium text-gray-700">Where the application starts</p>
                {stats.entry_points.map((e, i) => <p key={i} className="break-words font-mono text-xs leading-6 text-gray-600">{e}</p>)}
              </div>
            )}
            {!!stats.environment_variables_hint?.length && (
              <div>
                <p className="mb-1.5 text-[13px] font-medium text-gray-700">Environment variables the code refers to</p>
                <div className="flex flex-wrap gap-1.5">
                  {stats.environment_variables_hint.map((v, i) => <code key={i} className="rounded bg-gray-100 px-2 py-1 text-xs text-gray-700">{v}</code>)}
                </div>
              </div>
            )}
          </div>
        </Disclosure>
      )}
    </div>
  );
}

// ── Services ─────────────────────────────────────────────────────────────────

const SERVICE_TYPES: Record<string, { label: string; icon: LucideIcon; group: string }> = {
  frontend: { label: 'Website / web app', icon: Monitor, group: 'user' },
  static: { label: 'Static website', icon: Globe, group: 'user' },
  mobile: { label: 'Mobile app', icon: Smartphone, group: 'user' },
  desktop: { label: 'Desktop app', icon: Monitor, group: 'user' },
  backend: { label: 'Backend / API', icon: Server, group: 'server' },
  worker: { label: 'Background worker', icon: Cpu, group: 'server' },
  database: { label: 'Database', icon: Database, group: 'data' },
  cache: { label: 'Cache', icon: Zap, group: 'data' },
  queue: { label: 'Message queue', icon: Layers, group: 'data' },
};
const SERVICE_GROUPS = [
  ['user', 'What your users see', 'The parts people open in a browser or on a device.'],
  ['server', 'What runs on the server', 'The parts that handle requests and do the work.'],
  ['data', 'Where data is kept', 'Databases, caches and queues the application relies on.'],
  ['other', 'Other services', undefined],
] as const;

export function ServicesView({ apps }: { apps: DiscoveredApp[] }) {
  const typeOf = (a: DiscoveredApp) => SERVICE_TYPES[String(a.type).toLowerCase()];
  return (
    <div className="space-y-7">
      {SERVICE_GROUPS.map(([group, title, hint]) => {
        const items = apps.filter((a) => (typeOf(a)?.group ?? 'other') === group);
        return items.length > 0 && (
          <Block key={group} title={title} hint={hint}>
            <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
              {items.map((app, i) => {
                const type = typeOf(app);
                const logo = findTechLogo(app.tech) ?? findTechLogo(app.name);
                return (
                  <div key={i} className="card p-4">
                    <div className="flex items-start gap-3">
                      {logo
                        ? <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg border border-gray-200 bg-white"><TechLogo logo={logo} /></span>
                        : <IconTile icon={type?.icon ?? Box} />}
                      <div className="min-w-0">
                        <p className="break-words text-sm font-semibold text-gray-800">{app.name}</p>
                        <p className="text-[13px] text-gray-500">{type?.label ?? humanize(String(app.type || 'Service'))}</p>
                      </div>
                    </div>
                    <dl className="mt-3 space-y-1.5 border-t border-gray-100 pt-3 text-[13px]">
                      {([['Built with', app.tech], ['Port', app.port], ['Folder', app.path && (app.path === '.' ? 'Project root' : `${app.path}/`)]] as const)
                        .map(([k, v]) => v ? <div key={k} className="flex justify-between gap-4"><dt className="text-gray-500">{k}</dt><dd className="min-w-0 break-words text-right text-gray-800">{v}</dd></div> : null)}
                    </dl>
                  </div>
                );
              })}
            </div>
          </Block>
        );
      })}
    </div>
  );
}

// ── Docker ───────────────────────────────────────────────────────────────────

export function DockerView({ value }: { value: unknown }) {
  const files = splitNamedFiles(asText(value), 'Dockerfile');
  const dockerfile = files.find((f) => /dockerfile/i.test(f.name));
  const facts = dockerfile && dockerfileFacts(dockerfile.content);
  const compose = files.find((f) => /compose/i.test(f.name));
  const services = compose ? composeServices(compose.content) : [];
  return (
    <div className="space-y-7">
      <div className="grid items-start gap-7 xl:auto-cols-fr xl:grid-flow-col">
      {facts?.baseImage && (
        <Block title="How your app is packaged">
          <div className="card p-4">
            <Facts items={[
              ['Starts from', <code className="font-mono text-[13px]">{facts.baseImage}</code>],
              ['Listens on port', facts.ports.join(', ')],
              ['Runs as', !facts.user ? 'Image default user' : /^(root|0)(:|$)/.test(facts.user) ? 'root (full access)' : `${facts.user} (not root)`],
              ['Built-in health check', facts.healthcheck ? 'Yes' : 'No'],
              ['Build stages', facts.stages],
            ]} />
          </div>
        </Block>
      )}
      {services.length > 0 && (
        <Block title="Running it on your computer" hint="docker-compose.yml starts these containers together for local use.">
          <ul className="card divide-y divide-gray-100">
            {services.map((s) => (
              <li key={s.name} className="flex flex-wrap items-center gap-x-4 gap-y-1 px-4 py-3 text-sm">
                <span className="flex items-center gap-2 font-medium text-gray-800"><Box size={15} className="text-(--tone)" />{s.name}</span>
                <span className="text-[13px] text-gray-500">{s.image ? `Uses image ${s.image}` : 'Built from your code'}</span>
                {s.ports.length > 0 && <span className="text-[13px] text-gray-500 sm:ml-auto">{s.ports.length > 1 ? 'Ports' : 'Port'} {s.ports.join(', ')}</span>}
              </li>
            ))}
          </ul>
        </Block>
      )}
      </div>
      <Block title={files.length > 1 ? 'Files' : 'File'}><FileViewer files={files} /></Block>
    </div>
  );
}

// ── Terraform ────────────────────────────────────────────────────────────────

const RESOURCE_GROUPS: [ResourceGroup, string, LucideIcon][] = [
  ['compute', 'Running your app', Server], ['delivery', 'Receiving traffic', Globe], ['data', 'Storing data', HardDrive],
  ['network', 'Network', Network], ['security', 'Security and access', Lock], ['monitoring', 'Monitoring', Activity],
  ['other', 'Other', Archive],
];

export function TerraformView({ value }: { value: unknown }) {
  const { files, resources, error } = parseTerraform(value);
  if (!files.length && !resources.length && !error) return <PlainArtifact value={value} name="terraform" />;
  return (
    <div className="space-y-7">
      {error && <Note tone="warning"><b>These files could not be fully generated.</b> {error}</Note>}
      {resources.length > 0 && (
        <Block title={`${plural(resources.length, 'AWS resource')} in this draft`} hint="Nothing is created until you review and approve a plan on the Deployments page.">
          <div className="gap-3 sm:columns-2 xl:columns-3">
            {RESOURCE_GROUPS.map(([group, title, icon]) => {
              const items = resources.filter((r) => r.group === group);
              return items.length > 0 && (
                <div key={group} className="card mb-3 break-inside-avoid p-4">
                  <div className="flex items-center gap-3">
                    <IconTile icon={icon} />
                    <p className="text-sm font-semibold text-gray-800">{title}</p>
                    <span className="ml-auto text-[13px] tabular-nums text-gray-500">{items.length}</span>
                  </div>
                  <ul className="mt-3 space-y-2.5 border-t border-gray-100 pt-3">
                    {items.map((r) => (
                      <li key={`${r.type}.${r.name}`}>
                        <p className="text-sm text-gray-800">{r.label}</p>
                        {r.purpose && <p className="text-[13px] leading-5 text-gray-600">{r.purpose}</p>}
                        <p className="break-all font-mono text-[11px] text-gray-500">{r.type}.{r.name}</p>
                      </li>
                    ))}
                  </ul>
                </div>
              );
            })}
          </div>
        </Block>
      )}
      {files.length > 0 && <Block title={files.length > 1 ? 'Terraform files' : 'Terraform file'}><FileViewer files={files} /></Block>}
    </div>
  );
}

// ── Kubernetes ───────────────────────────────────────────────────────────────

const K8S_KINDS: Record<string, string> = {
  Deployment: 'Runs your app and replaces copies that fail', StatefulSet: 'Runs an app that keeps its own data',
  DaemonSet: 'Runs one copy on every server', Service: 'Gives your app a stable address inside the cluster',
  Ingress: 'Routes web traffic from outside to your app', ConfigMap: 'Holds settings', Secret: 'Holds passwords and keys',
  HorizontalPodAutoscaler: 'Adds or removes copies as load changes', PersistentVolumeClaim: 'Reserves disk storage',
  Namespace: 'Keeps these resources grouped together', NetworkPolicy: 'Limits which traffic is allowed',
  ServiceAccount: 'Identity the app runs as', PodDisruptionBudget: 'Keeps enough copies running during maintenance',
};

export function KubernetesView({ value }: { value: unknown }) {
  const text = asText(value);
  const docs = parseKubernetes(text);
  if (!docs.length) return <PlainArtifact value={value} name="kubernetes.yaml" />;
  return (
    <div className="space-y-7">
      <Note>For teams that run their own Kubernetes cluster. Infra Genie does not apply these files when it deploys.</Note>
      <div className="grid items-start gap-3 xl:grid-cols-2">
        {docs.map((d, i) => (
          <div key={i} className="card p-4">
            <p className="text-sm font-semibold text-gray-800">{humanize(d.kind)} <span className="font-normal text-gray-500">{d.name}</span></p>
            {K8S_KINDS[d.kind] && <p className="text-[13px] text-gray-500">{K8S_KINDS[d.kind]}</p>}
            {d.facts.length > 0 && <div className="my-4"><Facts items={d.facts} /></div>}
            <div className="mt-3"><Disclosure title="View YAML"><div className="overflow-hidden rounded-lg border border-gray-200"><CodeBlock content={d.content} /></div></Disclosure></div>
          </div>
        ))}
      </div>
      <Block title="Complete file"><FileViewer files={[{ name: 'kubernetes.yaml', content: stripFence(text) }]} /></Block>
    </div>
  );
}

// ── Monitoring ───────────────────────────────────────────────────────────────

function SeverityBadge({ severity }: { severity?: string }) {
  if (!severity) return null;
  const tone = /crit|page|high|emerg/i.test(severity) ? 'badge-danger' : /warn|medium/i.test(severity) ? 'badge-warning' : 'badge-neutral';
  return <span className={`badge ${tone} shrink-0`}>{humanize(severity)}</span>;
}

export function MonitoringView({ value }: { value: unknown }) {
  const view = parseMonitoring(value);
  const note = <Note>Suggested Prometheus settings. They are not switched on automatically; your team adds them to a Prometheus server.</Note>;
  if (!view) return <div className="space-y-6">{note}<PlainArtifact value={value} name="monitoring" /></div>;
  return (
    <div className="space-y-7">
      {note}
      {view.alerts.length > 0 && (
        <Block title="When you would be alerted">
          <div className="grid items-start gap-3 xl:grid-cols-2">
            {view.alerts.map((a, i) => (
              <div key={i} className="card p-4">
                <div className="flex items-start justify-between gap-3">
                  <p className="min-w-0 break-words text-sm font-semibold text-gray-800">{a.summary || humanize(a.name)}</p>
                  <SeverityBadge severity={a.severity} />
                </div>
                {a.description && <p className="mt-1 text-sm leading-6 text-gray-600">{a.description}</p>}
                {a.wait && <p className="mt-1 text-[13px] text-gray-500">Sent after the problem lasts {readableDuration(a.wait)}.</p>}
                {a.expr && (
                  <div className="mt-3">
                    <Disclosure title="View rule">
                      <p className="mb-1 font-mono text-xs text-gray-500">{a.name}</p>
                      <code className="block whitespace-pre-wrap break-words rounded-lg bg-gray-50 p-3 text-xs leading-5 text-gray-800">{a.expr}</code>
                    </Disclosure>
                  </div>
                )}
              </div>
            ))}
          </div>
        </Block>
      )}
      {view.targets.length > 0 && (
        <Block title="What is measured" hint="Where Prometheus would collect numbers from your app.">
          <div className="space-y-3">
            {view.targets.map((t, i) => (
              <div key={i} className="card p-4"><Facts items={[
                ['Service', t.name], ['Address', t.targets.join(', ')], ['Metrics page', t.path],
                ['Checked every', t.interval && readableDuration(t.interval)],
              ]} /></div>
            ))}
          </div>
        </Block>
      )}
      {Object.entries(view.rest).map(([k, v]) => <Block key={k} title={humanize(k)}><StructuredValue value={v} /></Block>)}
    </div>
  );
}

// ── Security ─────────────────────────────────────────────────────────────────

const SECURITY_TOPICS: [RegExp, string, LucideIcon][] = [
  [/vulnerab|risk|cve/i, 'Known risks to check in the libraries you use', AlertTriangle],
  [/image|container|docker/i, 'Making the container harder to attack', Box],
  [/network|firewall|cors/i, 'Controlling who can connect', Network],
  [/secret|credential/i, 'Keeping passwords and keys safe', KeyRound],
  [/rbac|access|auth|iam/i, 'Deciding who can do what', Lock],
  [/code|depend/i, 'Keeping the code safe', Code],
];

export function SecurityView({ value }: { value: unknown }) {
  const note = <Note>These are AI recommendations for your team to review, not the result of a security scan.</Note>;
  const obj = toObject(value);
  if (!obj) return <div className="space-y-6">{note}<PlainArtifact value={value} name="security" /></div>;
  const topics = Object.entries(obj).map(([key, v]) => {
    const match = SECURITY_TOPICS.find(([re]) => re.test(key));
    return { key, value: v, hint: match?.[1], icon: match?.[2] ?? Shield, risk: match === SECURITY_TOPICS[0] };
  }).sort((a, b) => Number(b.risk) - Number(a.risk));
  return (
    <div className="space-y-4">
      {note}
      <div className="gap-3 xl:columns-2">
      {topics.map((t) => (
        <div key={t.key} className="card mb-3 break-inside-avoid p-4">
          <div className="flex items-center gap-3">
            {t.risk
              ? <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-warning-bg text-warning"><t.icon size={17} /></span>
              : <IconTile icon={t.icon} />}
            <div className="min-w-0">
              <h4 className="text-sm font-semibold text-gray-800">{/^rbac$/i.test(t.key) ? 'Access control (RBAC)' : humanize(t.key)}</h4>
              {t.hint && <p className="text-[13px] text-gray-500">{t.hint}</p>}
            </div>
          </div>
          <div className="mt-3 border-t border-gray-100 pt-3"><StructuredValue value={t.value} /></div>
        </div>
      ))}
      </div>
    </div>
  );
}

// ── Cost ─────────────────────────────────────────────────────────────────────

/** The figure to lead with: the AI's own total, else one computed from its rows. */
function headlineCost(cost: CostView): { amount: number; column?: string; computed: boolean } {
  if (cost.total !== undefined) return { amount: cost.total, column: cost.totalColumn, computed: false };
  const column = cost.columns.find((c) => /^prod/i.test(c)) ?? cost.columns[0];
  return { amount: columnTotal(cost, column), column, computed: true };
}

export function CostView({ value }: { value: unknown }) {
  const note = <Note>A rough AI estimate, not an AWS quote. Your bill depends on traffic, region and the plan you approve.</Note>;
  const cost = parseCost(value);
  if (!cost) {
    const obj = toObject(value);
    return <div className="space-y-6">{note}{obj ? <StructuredValue value={obj as Json} /> : <PlainArtifact value={value} name="cost" />}</div>;
  }
  const headline = headlineCost(cost);
  const named = headline.column && headline.column !== MONTHLY ? headline.column : undefined;
  const barColumn = headline.column ?? cost.columns[0];
  const max = Math.max(...cost.rows.map((r) => r.amounts[barColumn] ?? 0), 1);
  const showBars = cost.rows.length > 1;
  return (
    <div className="space-y-7">
      <div>
        <p className="text-[13px] text-gray-500">Estimated monthly cost{named && ` (${named.toLowerCase()})`}</p>
        <p className="mt-0.5 text-4xl font-semibold tracking-tight text-(--tone)">
          {formatUsd(headline.amount)}<span className="ml-1.5 text-base font-normal tracking-normal text-gray-500">per month</span>
        </p>
        {headline.computed && <p className="mt-1 text-[13px] text-gray-500">Added up from the items below.</p>}
      </div>
      <Block title="Where the money goes" hint={showBars && cost.columns.length > 1 ? `Bars compare ${barColumn.toLowerCase()} costs.` : undefined}>
        <div className="card overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-gray-200 text-[13px] text-gray-500">
                <th scope="col" className="px-4 py-2.5 text-left font-medium">Item</th>
                {showBars && <th aria-hidden className="hidden w-2/5 sm:table-cell" />}
                {cost.columns.map((c) => <th key={c} scope="col" className="px-4 py-2.5 text-right font-medium">{c}</th>)}
              </tr>
            </thead>
            <tbody>
              {cost.rows.map((r, i) => (
                <tr key={i} className="border-b border-gray-100 hover:bg-gray-50">
                  <th scope="row" className="px-4 py-3 text-left font-medium text-gray-800">{r.label}</th>
                  {showBars && (
                    <td aria-hidden className="hidden sm:table-cell" title={`${r.label}: ${formatUsd(r.amounts[barColumn] ?? 0)} per month`}>
                      <span className="block h-2.5 rounded-r bg-(--tone-fill)" style={{ width: `${((r.amounts[barColumn] ?? 0) / max) * 100}%` }} />
                    </td>
                  )}
                  {cost.columns.map((c) => <td key={c} className="px-4 py-3 text-right tabular-nums text-gray-700">{r.amounts[c] === undefined ? '–' : formatUsd(r.amounts[c])}</td>)}
                </tr>
              ))}
            </tbody>
            {cost.rows.length > 1 && (
              <tfoot>
                <tr className="bg-gray-50 font-semibold text-gray-900">
                  <th scope="row" className="px-4 py-3 text-left">Sum of items</th>
                  {showBars && <td aria-hidden className="hidden sm:table-cell" />}
                  {cost.columns.map((c) => <td key={c} className="px-4 py-3 text-right tabular-nums">{formatUsd(columnTotal(cost, c))}</td>)}
                </tr>
              </tfoot>
            )}
          </table>
        </div>
      </Block>
      {Object.entries(cost.rest).map(([k, v]) => <Block key={k} title={humanize(k)}><StructuredValue value={v} /></Block>)}
      {note}
    </div>
  );
}

export function ArchitectureNotes({ notes }: { notes: string[] }) {
  return (
    <Block title="Ideas to make it stronger" hint="Optional improvements suggested by the AI.">
      <BulletList items={notes.map((n, i) => <RichText key={i} text={n} />)} />
    </Block>
  );
}
