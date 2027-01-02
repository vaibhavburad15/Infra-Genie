/** Live monitoring of one project: overview, metrics and logs. */
import { useEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from 'react';
import { ArrowLeft, CircleCheck, CloudOff, FileText, Gauge, LayoutDashboard, RefreshCw, Table2 } from 'lucide-react';
import { getMonitorCharts, getMonitoredProject, timeAgo, type MonitoredProject, type MonitorRange } from '@/api';
import { EmptyState, ErrorBanner, LoadingState } from '@/components/ui';
import KpiStrip from './KpiStrip';
import { OpenAppLink } from './LiveApps';
import LogViewer from './LogViewer';
import type { Marks } from './MetricChart';
import Metrics from './Metrics';
import PartCard from './PartCard';
import { STATUS, dateTime, elapsed } from './format';
import { usePolled } from './usePolled';

type Tab = 'overview' | 'metrics' | 'logs';
/** The log list puts its own reload here, for the refresh button at the top. */
export type TabReload = RefObject<(() => Promise<void>) | null>;
const RANGES: { key: MonitorRange; label: string; name: string; hours: number }[] = [
  { key: '1h', label: '1h', name: 'last hour', hours: 1 }, { key: '6h', label: '6h', name: 'last 6 hours', hours: 6 },
  { key: '24h', label: '24h', name: 'last 24 hours', hours: 24 }, { key: '7d', label: '7d', name: 'last 7 days', hours: 168 },
];

/** The longest period the app has been running for, so new apps do not start with empty charts. */
function startRange(deployedAt: string | null): MonitorRange {
  const hours = deployedAt ? (Date.now() - new Date(deployedAt).getTime()) / 3600_000 : 24;
  return [...RANGES].reverse().find((r) => r.hours <= Math.min(24, hours))?.key ?? '1h';
}

function headline(project: MonitoredProject): string {
  if (project.status === 'up') return 'Everything is running';
  if (project.status === 'pending') return 'First check running';
  if (project.status === 'unknown') return 'Status unknown';
  const broken = project.parts.filter((p) => p.status === 'down');
  return `${project.parts.length > 1 ? `The ${broken.map((p) => p.label.toLowerCase()).join(' and ')} ${broken.length > 1 ? 'are' : 'is'}` : 'The app is'} down`;
}

function StatusLine({ project }: { project: MonitoredProject }) {
  const s = STATUS[project.status];
  const checked = project.parts.map((p) => p.checked_at).filter(Boolean).sort().pop();
  const ink = { up: 'text-success', down: 'text-danger', unknown: 'text-warning', pending: 'text-info', not_deployed: 'text-gray-600' }[project.status];
  const facts = [
    project.status === 'up' && project.since && `No problems for ${elapsed(project.since)}`,
    project.environment && <><span className="capitalize">{project.environment}</span>{project.region && `, ${project.region}`}</>,
    project.deployed_at && <span title={dateTime(project.deployed_at)}>Deployed {timeAgo(project.deployed_at)}</span>,
    checked && `Checked ${timeAgo(checked)}, every ${project.check_interval_seconds} s`,
  ].filter(Boolean);
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[13px] text-gray-500" role="status">
      <span className={`inline-flex items-center gap-2 font-semibold ${ink}`}>
        <span className="relative flex h-2.5 w-2.5">
          {project.status !== 'unknown' && <span className={`absolute inline-flex h-full w-full rounded-full opacity-60 motion-safe:animate-ping ${s.dot}`} style={{ animationDuration: '2s' }} />}
          <span className={`relative inline-flex h-2.5 w-2.5 rounded-full ${s.dot}`} />
        </span>
        {headline(project)}
      </span>
      {/* The divider of the first fact on each line is pushed out of sight. */}
      <div className="min-w-0 overflow-hidden"><div className="-ml-[13px] flex flex-wrap gap-y-1">
        {facts.map((f, i) => <span key={i} className="relative px-3 before:absolute before:left-0 before:top-1 before:h-3 before:w-px before:bg-gray-300">{f}</span>)}
      </div></div>
    </div>
  );
}

function Incidents({ project }: { project: MonitoredProject }) {
  const open = project.outages.filter((o) => !o.ended_at).length;
  return (
    <section className="card overflow-hidden">
      <div className="card-header"><h2 className="section-title">Outages</h2><span className={`text-xs ${open ? 'font-medium text-danger' : 'text-gray-500'}`}>{open ? `${open} ongoing` : project.outages.length ? 'None ongoing' : ''}</span></div>
      {project.outages.length === 0 ? (
        <p className="flex items-center gap-2 px-5 py-5 text-sm text-gray-500"><CircleCheck size={16} className="text-success" /> No outages recorded.</p>
      ) : (
        <div className="max-h-96 overflow-auto">
          <table className="w-full min-w-[620px] text-left text-[13px]">
            <thead className="sticky top-0 bg-gray-50 text-xs text-gray-500"><tr>{['State', 'Service', 'What happened', 'Started', 'Duration'].map((h, i) => <th key={h} className={`px-3 py-2 font-medium first:pl-5 last:pr-5 ${i === 4 ? 'text-right' : ''}`}>{h}</th>)}</tr></thead>
            <tbody>
              {project.outages.map((o) => (
                <tr key={o.id} className="border-t border-gray-100 align-top">
                  <td className="py-2.5 pl-5 pr-3"><span className={`badge ${!o.ended_at ? 'badge-danger' : o.end_reason === 'stopped' ? 'badge-neutral' : 'badge-success'}`}>{!o.ended_at ? 'Ongoing' : o.end_reason === 'stopped' ? 'App removed' : 'Recovered'}</span></td>
                  <td className="px-3 py-2.5 font-medium text-gray-800">{o.label}</td>
                  <td className="px-3 py-2.5 text-gray-600">{o.error}</td>
                  <td className="whitespace-nowrap px-3 py-2.5 tabular-nums text-gray-600">{dateTime(o.started_at)}</td>
                  <td className={`whitespace-nowrap py-2.5 pl-3 pr-5 text-right tabular-nums ${o.ended_at ? 'text-gray-800' : 'font-medium text-danger'}`}>{elapsed(o.started_at, o.ended_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

const NO_MARKS: Marks = { deployedAt: null, outages: [] };

/** `title` and `onBack` belong to the full page; project details has its own heading. */
export default function ProjectMonitor({ projectId, title, onBack }: { projectId: string; title?: string; onBack?: () => void }) {
  const [tab, setTab] = useState<Tab>('overview');
  const [live, setLive] = useState(true);
  const [picked, setPicked] = useState<MonitorRange | null>(null);
  const [asTable, setAsTable] = useState(false);
  const [zoom, setZoom] = useState<[number, number] | null>(null);
  const [opened, setOpened] = useState<string | null>(null);
  const [until, setUntil] = useState<number | null>(null);
  const { data, error, reload } = usePolled(projectId, () => getMonitoredProject(projectId), 15, !live);

  const deployed = !!data && data.status !== 'not_deployed';
  const deployedAt = data?.deployed_at ?? null;
  const fitting = useMemo(() => startRange(deployedAt), [deployedAt]);
  const range = picked ?? fitting;
  const wanted = deployed && tab !== 'logs';
  // The key is empty until it is known what to ask for; AWS bills the client for each request.
  const metrics = usePolled(deployed ? `${projectId}/${range}` : '', async () => (deployed ? getMonitorCharts(projectId, range) : null), 60, !live || !wanted);
  const charts = metrics.data;

  const marks = useMemo<Marks>(() => (!data ? NO_MARKS : {
    deployedAt: data.deployed_at ? new Date(data.deployed_at).getTime() / 1000 : null,
    outages: data.outages.map((o) => ({ from: new Date(o.started_at).getTime() / 1000, to: (o.ended_at ? new Date(o.ended_at).getTime() : Date.now()) / 1000, label: o.label })),
  }), [data]);

  const tabReload: TabReload = useRef(null);
  const [refreshing, setRefreshing] = useState(false);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const refresh = async () => {
    setRefreshing(true);
    // Half a second at least, so a fast answer is still seen to have happened.
    await Promise.all([reload(), wanted ? metrics.reload() : tabReload.current?.(), new Promise((done) => setTimeout(done, 500))]);
    if (mounted.current) setRefreshing(false);
  };
  const openChart = (id: string) => { setTab('metrics'); setOpened(id); };
  const app = data?.parts.find((p) => p.key === 'frontend') ?? data?.parts[0];

  let body: ReactNode;
  if (!data) {
    body = !error && <div className="card"><LoadingState label="Loading status…" /></div>;
  } else if (!deployed) {
    body = (
      <>
        <div className="card"><EmptyState icon={CloudOff} title="Not deployed yet" description="Monitoring starts by itself after this project is deployed with Infra Genie. There is nothing to set up." /></div>
        {data.outages.length > 0 && <Incidents project={data} />}
      </>
    );
  } else {
    const tabs = [
      { key: 'overview' as const, label: 'Overview', icon: LayoutDashboard }, { key: 'metrics' as const, label: 'Metrics', icon: Gauge },
      ...(data.can_manage ? [{ key: 'logs' as const, label: 'Logs', icon: FileText }] : []),
    ];
    const notice = (
      <>
        {metrics.error && <ErrorBanner message={`The charts could not be updated. ${metrics.error}`} />}
        {charts?.aws_error && <ErrorBanner message={<>AWS data is missing. {charts.aws_error}</>} />}
        {charts?.notes.map((n) => <p key={n} className="text-sm text-gray-600">{n}</p>)}
      </>
    );
    body = (
      <>
        {(data.status === 'down' || data.status === 'unknown') && data.reason && (
          <div className={`rounded-lg border-l-4 px-4 py-3 text-sm ${data.status === 'down' ? 'border-(--viz-error) bg-danger-bg text-danger' : 'border-amber-500 bg-warning-bg text-warning'}`}>
            <b className="font-semibold">{headline(data)}{data.status === 'down' && data.since ? ` for ${elapsed(data.since)}` : ''}.</b> {data.reason}
          </div>
        )}
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-gray-200">
          <div role="group" aria-label="View" className="-mb-px flex">
            {tabs.map((t) => (
              <button key={t.key} type="button" aria-pressed={tab === t.key} onClick={() => setTab(t.key)}
                className={`flex items-center gap-2 border-b-2 px-3.5 pb-2.5 pt-1.5 text-sm font-medium transition-colors ${tab === t.key ? 'border-primary text-gray-900' : 'border-transparent text-gray-500 hover:text-gray-800'}`}>
                <t.icon size={15} />{t.label}
              </button>
            ))}
          </div>
          <span className="flex-1" />
          {tab !== 'logs' && (
            <div className="flex items-center gap-2 pb-2">
              {tab === 'metrics' && (
                <button type="button" aria-pressed={asTable} onClick={() => setAsTable(!asTable)} className={`btn btn-secondary btn-sm btn-icon ${asTable ? 'border-primary! text-primary!' : ''}`} aria-label="Show as tables" title="Show as tables"><Table2 size={15} /></button>
              )}
              <div role="group" aria-label="Period" className="inline-flex rounded-lg border border-gray-200 bg-white p-0.5">
                {RANGES.map((r) => (
                  <button key={r.key} type="button" aria-pressed={range === r.key} aria-label={`Show the ${r.name}`} onClick={() => { setPicked(r.key); setZoom(null); }}
                    className={`rounded-md px-2.5 py-1 text-xs font-medium tabular-nums transition-colors ${range === r.key ? 'bg-primary-50 text-primary' : 'text-gray-500 hover:text-gray-800'}`}>{r.label}</button>
                ))}
              </div>
            </div>
          )}
        </div>
        {tab === 'overview' && (
          <>
            {notice}
            <div className={`transition-opacity ${metrics.isCurrent || !charts ? '' : 'opacity-50'}`}><KpiStrip project={data} charts={charts?.charts ?? (metrics.error ? [] : undefined)} rangeLabel={RANGES.find((r) => r.key === range)!.name} onOpen={openChart} /></div>
            <section className="card @container overflow-hidden">
              <div className="card-header"><h2 className="section-title">Services</h2><span className="text-xs text-gray-500">Checked from outside AWS</span></div>
              <div className="divide-y divide-gray-100">{data.parts.map((p) => <PartCard key={p.key} projectId={projectId} part={p} canManage={data.can_manage} onSaved={() => void reload()} />)}</div>
            </section>
            <Incidents project={data} />
          </>
        )}
        {tab === 'metrics' && (
          <>
            {notice}
            {!charts ? (!metrics.error && <div className="card"><LoadingState label="Reading charts from AWS…" /></div>) : (
              <div className={`transition-opacity ${metrics.isCurrent ? '' : 'opacity-50'}`}>
                <Metrics charts={charts.charts} period={charts.period_seconds} marks={marks} asTable={asTable} zoom={zoom} onZoom={setZoom} opened={opened} onOpen={setOpened}
                  onLogs={data.can_manage ? (at) => { setUntil(at); setOpened(null); setTab('logs'); } : undefined} />
              </div>
            )}
          </>
        )}
        {tab === 'logs' && data.can_manage && <LogViewer projectId={projectId} tabReload={tabReload} live={live} until={until} onUntil={setUntil} />}
      </>
    );
  }
  return (
    <>
      <div className={`flex flex-wrap items-center gap-x-4 gap-y-3 ${title ? '' : 'mb-4'}`}>
        <div className="flex min-w-0 flex-1 basis-80 items-center gap-3">
          {onBack && <button type="button" onClick={onBack} className="btn btn-secondary btn-sm btn-icon shrink-0" aria-label="Back to all projects" title="Back to all projects"><ArrowLeft size={16} /></button>}
          <div className="min-w-0">
            {title && <h1 className="page-title truncate">{title}</h1>}
            {data && deployed && <StatusLine project={data} />}
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {deployed && (
            <button type="button" aria-pressed={live} onClick={() => setLive(!live)} className="btn btn-secondary btn-sm" title={live ? 'Updates by itself. Click to pause.' : 'Paused. Click to update by itself again.'}>
              <span className={`h-2 w-2 rounded-full ${live ? 'bg-emerald-500 motion-safe:animate-pulse' : 'bg-gray-400'}`} /> {live ? 'Live' : 'Paused'}
            </button>
          )}
          <button type="button" onClick={() => void refresh()} disabled={refreshing} className="btn btn-secondary btn-sm">
            <RefreshCw size={14} className={refreshing ? 'animate-spin' : ''} /> Refresh
          </button>
          {title && app && <OpenAppLink url={app.url} name={title} primary />}
        </div>
      </div>
      <div className="space-y-4">
        {error && <ErrorBanner message={data ? `The status could not be updated. ${error}` : error} />}
        {body}
      </div>
    </>
  );
}
