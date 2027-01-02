/** Live monitoring of one project: status, charts and logs. */
import { useState, type ReactNode } from 'react';
import { CheckCircle2, CircleHelp, CloudOff, Loader2, XCircle } from 'lucide-react';
import { getMonitorCharts, getMonitoredProject, timeAgo, type MonitoredProject, type MonitorRange } from '@/api';
import { EmptyState, ErrorBanner, LoadingState } from '@/components/ui';
import LogViewer from './LogViewer';
import MetricChart from './MetricChart';
import PartCard from './PartCard';
import { dateTime, elapsed, percent } from './format';
import { usePolled } from './usePolled';

type Tab = 'status' | 'charts' | 'logs';
const RANGES: { key: MonitorRange; label: string }[] = [
  { key: '1h', label: '1 hour' }, { key: '6h', label: '6 hours' }, { key: '24h', label: '24 hours' }, { key: '7d', label: '7 days' },
];

function Segmented<T extends string>({ label, value, options, onChange }: {
  label: string; value: T; options: { key: T; label: string }[]; onChange: (value: T) => void;
}) {
  return (
    <div role="group" aria-label={label} className="inline-flex rounded-lg border border-gray-200 bg-gray-50 p-0.5">
      {options.map((o) => (
        <button key={o.key} type="button" aria-pressed={value === o.key} onClick={() => onChange(o.key)}
          className={`rounded-md px-3 py-1 text-[13px] font-medium transition-colors ${value === o.key ? 'bg-white text-gray-900 shadow-(--shadow-card)' : 'text-gray-500 hover:text-gray-800'}`}>
          {o.label}
        </button>
      ))}
    </div>
  );
}

function Banner({ project }: { project: MonitoredProject }) {
  const broken = project.parts.filter((p) => p.status === 'down');
  const names = broken.map((p) => p.label.toLowerCase()).join(' and ');
  const since = project.since ? elapsed(project.since) : null;
  const view = {
    up: { icon: CheckCircle2, box: 'border-(--badge-success-line,#abefc6) bg-success-bg', ink: 'text-success', title: 'Everything is running', text: since ? `No problems for ${since}.` : '' },
    down: {
      icon: XCircle, box: 'border-(--badge-danger-line,#fecdca) bg-danger-bg', ink: 'text-danger',
      title: `${project.parts.length > 1 ? `The ${names} ${broken.length > 1 ? 'are' : 'is'}` : 'The app is'} down`, text: `${since ? `For ${since}. ` : ''}${project.reason ?? ''}`,
    },
    unknown: { icon: CircleHelp, box: 'border-(--badge-warning-line,#fedf89) bg-warning-bg', ink: 'text-warning', title: 'Status unknown', text: project.reason ?? '' },
    pending: { icon: Loader2, box: 'border-(--badge-info-line,#b2ddff) bg-info-bg', ink: 'text-info', title: 'First check running', text: 'The first result is ready in about a minute.' },
  }[project.status as 'up' | 'down' | 'unknown' | 'pending'];
  const checked = project.parts.map((p) => p.checked_at).filter(Boolean).sort().pop();
  return (
    <div className={`flex flex-wrap items-center gap-x-4 gap-y-3 rounded-xl border px-5 py-4 ${view.box}`} role="status">
      <view.icon size={30} strokeWidth={1.9} className={`shrink-0 ${view.ink} ${project.status === 'pending' ? 'animate-spin' : ''}`} />
      <div className="min-w-0 flex-1 basis-56">
        <p className={`text-lg font-semibold leading-6 ${view.ink}`}>{view.title}</p>
        <p className="text-sm text-gray-600">{view.text}</p>
      </div>
      <dl className="flex gap-6">
        {(['24h', '7d'] as const).map((k) => {
          const u = project.uptime[k];
          const full = u && Date.now() - new Date(u.since).getTime() > (k === '24h' ? 23 : 7 * 24 - 1) * 3600_000;
          return (
            <div key={k}>
              <dt className="text-xs text-gray-600">Uptime {k === '24h' ? '24 hours' : '7 days'}</dt>
              <dd className="text-xl font-semibold leading-7 tabular-nums text-gray-900">{percent(u?.percent)}</dd>
              {u && !full && <dd className="text-xs text-gray-500">over {elapsed(u.since)}</dd>}
            </div>
          );
        })}
      </dl>
      {checked && <p className="w-full text-xs text-gray-500">Checked every {project.check_interval_seconds} seconds. Last check: {timeAgo(checked)}.</p>}
    </div>
  );
}

function Outages({ project }: { project: MonitoredProject }) {
  return (
    <section className="card overflow-hidden">
      <div className="card-header"><h4 className="section-title">Outages</h4></div>
      {project.outages.length === 0 ? <p className="px-5 py-6 text-sm text-gray-500">No outages recorded.</p> : (
        <ul className="max-h-96 divide-y divide-gray-100 overflow-y-auto">
          {project.outages.map((o) => (
            <li key={o.id} className="flex flex-wrap items-baseline gap-x-4 gap-y-0.5 px-5 py-3 text-sm">
              <span className="w-36 shrink-0 tabular-nums text-gray-500">{dateTime(o.started_at)}</span>
              <span className="w-20 shrink-0 font-medium text-gray-800">{o.label}</span>
              <span className="min-w-0 flex-1 basis-52 text-gray-600">{o.error}</span>
              <span className={`shrink-0 tabular-nums ${o.ended_at ? 'text-gray-800' : 'font-medium text-danger'}`}>
                {o.ended_at ? `${elapsed(o.started_at, o.ended_at)}${o.end_reason === 'stopped' ? ' (then removed)' : ''}` : `Still down, ${elapsed(o.started_at)}`}
              </span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function Charts({ projectId }: { projectId: string }) {
  const [range, setRange] = useState<MonitorRange>('24h');
  const [asTable, setAsTable] = useState(false);
  const { data, isCurrent, error, loading } = usePolled(`${projectId}/${range}`, () => getMonitorCharts(projectId, range), 60);
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        <Segmented label="Period" value={range} options={RANGES} onChange={setRange} />
        <label className="flex cursor-pointer items-center gap-2 text-sm text-gray-700">
          <input type="checkbox" className="h-4 w-4 accent-(--color-primary)" checked={asTable} onChange={(e) => setAsTable(e.target.checked)} /> Show as tables
        </label>
        {loading && data && <Loader2 size={16} className="animate-spin text-gray-400" aria-label="Updating" />}
      </div>
      {error && <ErrorBanner message={error} />}
      {data?.aws_error && <ErrorBanner message={<>AWS data is missing. {data.aws_error}</>} />}
      {data?.notes.map((n) => <p key={n} className="text-sm text-gray-600">{n}</p>)}
      {!data ? (!error && <div className="card"><LoadingState label="Reading charts from AWS…" /></div>) : (
        <div className={`grid grid-cols-1 gap-4 transition-opacity xl:grid-cols-2 ${isCurrent ? '' : 'opacity-50'}`}>
          {data.charts.map((c) => <MetricChart key={c.id} chart={c} periodSeconds={data.period_seconds} asTable={asTable} />)}
        </div>
      )}
    </div>
  );
}

export default function ProjectMonitor({ projectId }: { projectId: string }) {
  const [tab, setTab] = useState<Tab>('status');
  const { data, error, reload } = usePolled(projectId, () => getMonitoredProject(projectId), 15);

  if (!data || data.id !== projectId) return error ? <ErrorBanner message={error} /> : <div className="card"><LoadingState label="Loading status…" /></div>;
  let body: ReactNode;
  if (data.status === 'not_deployed') {
    body = (
      <>
        <div className="card"><EmptyState icon={CloudOff} title="Not deployed yet" description="Monitoring starts by itself after this project is deployed with Infra Genie. There is nothing to set up." /></div>
        {data.outages.length > 0 && <Outages project={data} />}
      </>
    );
  } else {
    const tabs: { key: Tab; label: string }[] = [
      { key: 'status', label: 'Status' }, { key: 'charts', label: 'Charts' }, ...(data.can_manage ? [{ key: 'logs' as const, label: 'Logs' }] : []),
    ];
    const open = tabs.some((t) => t.key === tab) ? tab : 'status';
    body = (
      <>
        <Banner project={data} />
        <Segmented label="View" value={open} options={tabs} onChange={setTab} />
        {open === 'status' && (
          <>
            <div className={`grid grid-cols-1 gap-4 ${data.parts.length > 1 ? 'xl:grid-cols-2' : ''}`}>
              {data.parts.map((p) => <PartCard key={p.key} projectId={projectId} part={p} canManage={data.can_manage} onSaved={() => void reload()} />)}
            </div>
            <Outages project={data} />
          </>
        )}
        {open === 'charts' && <Charts projectId={projectId} />}
        {open === 'logs' && <LogViewer projectId={projectId} />}
      </>
    );
  }
  return <div className="space-y-5">{error && <ErrorBanner message={`The status could not be updated. ${error}`} />}{body}</div>;
}
