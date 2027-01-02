/** One deployment report, readable on screen and downloadable as a PDF. */
import { useEffect, useState, type ReactNode } from 'react';
import { Activity, ArrowLeft, Boxes, CircleAlert, CircleCheck, CircleX, Container, Database, Download, FileX2, Globe, KeyRound, Loader2, Network, ShieldCheck, TriangleAlert, type LucideIcon } from 'lucide-react';
import { ApiError, downloadReportPdf, getReport, type DeploymentReport, type ReportResources } from '@/api';
import { EmptyState, ErrorBanner, LoadingState } from '@/components/ui';
import { OpenAppLink } from '@/components/monitoring/LiveApps';
import { dateTime, duration, elapsed, millis, percent } from '@/components/monitoring/format';
import { OUTCOME, fullDate, isRollback, usdRange } from './outcome';

const GROUP: Record<string, { icon: LucideIcon; tone: string }> = {
  compute: { icon: Container, tone: 'bg-accent-50 text-accent-700' }, data: { icon: Database, tone: 'bg-info-bg text-info' },
  web: { icon: Globe, tone: 'bg-success-bg text-success' }, network: { icon: Network, tone: 'bg-primary-50 text-primary' },
  other: { icon: KeyRound, tone: 'bg-gray-100 text-gray-600' },
};
const LEVEL = {
  high: { label: 'Fix now', badge: 'badge-danger' }, medium: { label: 'Plan it', badge: 'badge-warning' }, low: { label: 'Good to have', badge: 'badge-neutral' },
};

function Section({ title, note, children }: { title: string; note?: ReactNode; children: ReactNode }) {
  return (
    <section className="card overflow-hidden">
      <div className="card-header"><h2 className="section-title">{title}</h2>{note && <span className="text-xs text-gray-500">{note}</span>}</div>
      {children}
    </section>
  );
}

function Tile({ label, value, note }: { label: string; value: string; note: string }) {
  return (
    <div className="card min-w-0 px-4 py-3">
      <p className="truncate text-xs font-medium text-gray-500">{label}</p>
      <p className="mt-1 text-[22px] font-semibold leading-7 tabular-nums tracking-tight text-gray-900">{value}</p>
      <p className="text-[11px] leading-4 text-gray-500">{note}</p>
    </div>
  );
}

function Resources({ resources }: { resources: ReportResources }) {
  return (
    <ul className="divide-y divide-gray-100">
      {resources.groups.map((g) => {
        const { icon: Icon, tone } = GROUP[g.key] ?? { icon: Boxes, tone: 'bg-gray-100 text-gray-600' };
        return (
          <li key={g.key} className="flex gap-3.5 px-5 py-3.5">
            <span className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-lg ${tone}`}><Icon size={17} /></span>
            <div className="min-w-0 flex-1">
              <p className="flex items-baseline justify-between gap-3 text-sm font-medium text-gray-900">{g.label}<span className="tabular-nums text-gray-600">{g.count}</span></p>
              <p className="mt-0.5 text-[13px] leading-5 text-gray-500">{g.items.map((i) => (i.count > 1 ? `${i.name} (${i.count})` : i.name)).join(', ')}</p>
            </div>
          </li>
        );
      })}
    </ul>
  );
}

function Uptime({ report }: { report: DeploymentReport }) {
  const m = report.monitoring;
  const live = report.now?.state === 'live';
  if (!m) return <p className="px-5 py-5 text-sm text-gray-500">{live ? 'Not measured yet. Monitoring checks the app every 30 seconds once it is running, and the numbers then appear here.' : 'No outside checks are stored for the time this deployment was live.'}</p>;
  const facts: [string, string][] = [
    ['Uptime', percent(m.uptime)], ...m.response.map((r): [string, string] => [`${r.part} response time`, millis(r.ms)]),
    ['Failed checks', `${m.failed_checks.toLocaleString()} of ${m.checks.toLocaleString()}`], ['Outages', String(m.outage_count)],
  ];
  return (
    <>
      <dl className="grid grid-cols-2 gap-x-4 gap-y-4 px-5 py-4 sm:grid-cols-[repeat(auto-fit,minmax(120px,1fr))]">
        {facts.map(([k, v]) => <div key={k}><dt className="text-xs text-gray-500">{k}</dt><dd className="mt-0.5 text-lg font-semibold tabular-nums text-gray-900">{v}</dd></div>)}
      </dl>
      {m.outages.length > 0 && (
        <ul className="divide-y divide-gray-100 border-t border-gray-100">
          {m.outages.map((o) => (
            <li key={o.started_at + o.label} className="flex flex-wrap justify-between gap-x-4 gap-y-0.5 px-5 py-2.5 text-[13px]">
              <span className="min-w-0 text-gray-600"><span className="font-medium text-gray-800">{o.label}</span> {o.error}</span>
              <span className="whitespace-nowrap tabular-nums text-gray-500">{dateTime(o.started_at)}, {o.ended_at ? elapsed(o.started_at, o.ended_at) : 'still down'}</span>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

/** What happened to the deployment after the report was written. */
function sinceThen(report: DeploymentReport): string | null {
  const on = report.now?.at ? ` on ${fullDate(report.now.at)}` : '';
  switch (report.now?.state) {
    case 'rolled_back': return `This deployment was rolled back${on}. Its link no longer works.`;
    case 'rolling_back': return 'This deployment is being rolled back right now.';
    case 'rollback_failed': return `A rollback was started${on} but did not finish. Some resources may still be billed.`;
    case 'replaced': return `A newer deployment of this project went live${on}.`;
    case 'changed': return 'This deployment was changed again after this report.';
    case 'deleted': return 'This deployment was deleted from InfraGenie after this report.';
    default: return null;
  }
}

function Body({ report, onMonitor }: { report: DeploymentReport; onMonitor: () => void }) {
  const o = OUTCOME[report.outcome], rollback = isRollback(report.outcome);
  const { protected: good, attention } = report.security;
  const notice = sinceThen(report), m = report.monitoring, gone = report.removed;
  const running = report.live_url && report.now && !['rolled_back', 'rolling_back', 'rollback_failed', 'deleted'].includes(report.now.state);
  const seconds = report.duration_seconds;
  const facts: [string, ReactNode][] = [
    ['Started', report.started_at && fullDate(report.started_at)], ['Finished', report.finished_at && fullDate(report.finished_at)],
    [rollback ? 'Started by' : 'Approved by', report.person], ['Environment', <span className="capitalize">{report.environment}</span>],
    ['Region', report.region], ['AWS account', report.aws_account], ['Setup', rollback ? null : report.setup],
  ];
  return (
    <>
      <div className="card flex flex-wrap items-center justify-between gap-4 px-5 py-4">
        <div className="min-w-0">
          <span className={`badge ${o.badge}`}><span className={`h-1.5 w-1.5 rounded-full ${o.dot}`} />{o.label}</span>
          <p className="mt-2 text-sm text-gray-800">{o.headline}</p>
          {report.live_url && (running
            ? <a href={report.live_url} target="_blank" rel="noopener noreferrer" className="mt-0.5 block break-all text-[13px] leading-6 text-info hover:underline">{report.live_url}</a>
            : <p className="mt-0.5 break-all text-[13px] leading-6 text-gray-500">{report.live_url}</p>)}
        </div>
        {running && <OpenAppLink url={report.live_url!} name={report.project} primary />}
      </div>

      {notice && <p className="flex items-start gap-2.5 rounded-[10px] border border-line bg-warning-bg px-4 py-3 text-sm text-warning" role="status"><CircleAlert size={16} className="mt-0.5 shrink-0" />{notice}</p>}

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Tile label="Duration" value={seconds == null ? '—' : duration(seconds * 1000)} note={rollback ? 'from start to last removal' : 'from approval to result'} />
        <Tile label={rollback ? 'AWS resources removed' : 'AWS resources'} value={String(gone?.count ?? report.resources.count)} note={rollback ? (report.resources.count ? `${report.resources.count} still in AWS` : 'nothing recorded as left') : report.outcome === 'failed' ? 'created before it stopped' : 'created in your account'} />
        {report.cost && <Tile label="Estimated cost" value={usdRange(report.cost.low, report.cost.high)} note="a month, not your AWS bill" />}
        {report.now && <Tile label="Uptime" value={percent(m?.uptime)} note={m ? `measured for ${elapsed(m.since, m.until)}` : 'not measured'} />}
      </div>

      {report.problem && (
        <section className="card border-l-4 border-l-red-500 px-5 py-4">
          <h2 className="flex items-center gap-2 text-sm font-semibold text-gray-900"><TriangleAlert size={16} className="text-danger" />{report.problem.title}</h2>
          <p className="mt-1.5 break-words text-sm leading-6 text-gray-600">{report.problem.reason}</p>
          {report.problem.fix && <p className="mt-2 text-sm leading-6 text-gray-800"><span className="font-semibold">How to fix it: </span>{report.problem.fix}</p>}
        </section>
      )}

      <div className="grid items-start gap-5 xl:grid-cols-[minmax(0,1fr)_340px]">
        <div className="min-w-0 space-y-5">
          {gone && (
            <Section title="What was removed" note={`${gone.count} AWS resources`}>
              {gone.groups.length ? <Resources resources={gone} /> : <p className="px-5 py-5 text-sm text-gray-500">No removed resources were recorded.</p>}
              {gone.notes.map((n) => <p key={n} className="border-t border-gray-100 px-5 py-3 text-[13px] text-gray-600">{n}</p>)}
            </Section>
          )}
          {report.resources.count > 0 && (
            <Section title={rollback ? 'Still in AWS' : report.outcome === 'failed' ? 'Created before it failed' : 'What was created'} note={`${report.resources.count} AWS resources`}>
              <Resources resources={report.resources} />
            </Section>
          )}
          {(good.length > 0 || attention.length > 0) && (
            <Section title="Security" note={`${good.length} protected, ${attention.length} to improve`}>
              <ul className="grid gap-x-6 gap-y-3.5 px-5 py-4 md:grid-cols-2">
                {good.map((x) => (
                  <li key={x.title} className="flex gap-2.5"><ShieldCheck size={16} className="mt-0.5 shrink-0 text-success" />
                    <div><p className="text-sm font-medium text-gray-900">{x.title}</p><p className="text-[13px] leading-5 text-gray-500">{x.detail}</p></div></li>
                ))}
              </ul>
              <ul className="divide-y divide-gray-100 border-t border-gray-100">
                {attention.map((x) => (
                  <li key={x.title} className="flex flex-col gap-x-4 gap-y-1.5 px-5 py-3.5 sm:flex-row">
                    <span className="w-28 shrink-0"><span className={`badge ${LEVEL[x.level].badge}`}>{LEVEL[x.level].label}</span></span>
                    <div className="min-w-0"><p className="text-sm font-medium text-gray-900">{x.title}</p>
                      <p className="text-[13px] leading-5 text-gray-500">{x.detail}</p><p className="mt-1 text-[13px] leading-5 text-gray-700">{x.fix}</p></div>
                  </li>
                ))}
              </ul>
            </Section>
          )}
          {report.checks.length > 0 && (
            <Section title="Health checks" note="right after the deployment">
              <ul className="divide-y divide-gray-100">
                {report.checks.map((c) => (
                  <li key={c.name} className="flex gap-2.5 px-5 py-3.5">
                    {c.passed ? <CircleCheck size={16} className="mt-0.5 shrink-0 text-success" /> : <CircleX size={16} className="mt-0.5 shrink-0 text-danger" />}
                    <div className="min-w-0"><p className="text-sm font-medium text-gray-900">{c.name}: {c.passed ? 'passed' : 'failed'}</p>
                      {c.detail && <p className="text-[13px] leading-5 text-gray-600">{c.detail}</p>}{c.url && <p className="break-all text-xs leading-5 text-gray-500">{c.url}</p>}</div>
                  </li>
                ))}
              </ul>
            </Section>
          )}
          {report.now && (
            <Section title="Uptime and performance" note={m && `${dateTime(m.since)} to ${dateTime(m.until)}`}>
              <Uptime report={report} />
              {report.now.state === 'live' && <div className="border-t border-gray-100 px-3 py-2"><button type="button" onClick={onMonitor} className="btn btn-ghost btn-sm"><Activity size={14} /> Open live monitoring</button></div>}
            </Section>
          )}
        </div>

        <div className="min-w-0 space-y-5">
          {report.next_steps.length > 0 && (
            <Section title="Next steps">
              <ol className="space-y-4 px-5 py-4">
                {report.next_steps.map((s, i) => (
                  <li key={s.title} className="flex gap-3"><span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-primary-50 text-xs font-semibold tabular-nums text-primary">{i + 1}</span>
                    <div className="min-w-0"><p className="text-sm font-medium leading-6 text-gray-900">{s.title}</p><p className="text-[13px] leading-5 text-gray-500">{s.detail}</p></div></li>
                ))}
              </ol>
            </Section>
          )}
          <Section title="Details">
            <dl className="divide-y divide-gray-100 px-5">
              {facts.filter(([, v]) => v).map(([k, v]) => <div key={k} className="flex justify-between gap-4 py-2.5 text-[13px]"><dt className="text-gray-500">{k}</dt><dd className="min-w-0 break-words text-right font-medium text-gray-800">{v}</dd></div>)}
            </dl>
          </Section>
          {!rollback && report.parts.length > 0 && (
            <Section title="How the app is set up">
              <ul className="divide-y divide-gray-100">{report.parts.map((p) => <li key={p.name} className="px-5 py-3"><p className="text-sm font-medium text-gray-900">{p.name}</p><p className="text-[13px] text-gray-500">{p.runs_on}</p></li>)}</ul>
            </Section>
          )}
          {report.cost && (
            <Section title="Cost estimate">
              <div className="px-5 py-4">
                <p className="text-lg font-semibold tabular-nums text-gray-900">{usdRange(report.cost.low, report.cost.high)} <span className="text-[13px] font-normal text-gray-500">a month</span></p>
                <p className="mt-1 text-[13px] text-gray-500">An estimate, not your AWS bill. It is based on:</p>
                <ul className="mt-2 list-disc space-y-1 pl-4 text-[13px] leading-5 text-gray-600">{report.cost.assumptions.map((a) => <li key={a}>{a}</li>)}</ul>
              </div>
            </Section>
          )}
          {report.limitations.length > 0 && (
            <Section title="Good to know"><div className="space-y-2 px-5 py-4 text-[13px] leading-5 text-gray-600">{report.limitations.map((l) => <p key={l}>{l}</p>)}</div></Section>
          )}
        </div>
      </div>
    </>
  );
}

export default function ReportView({ reportId, onBack, onMonitor, onViewDeployment }: {
  reportId: string; onBack: () => void; onMonitor: (projectId: string, name: string) => void; onViewDeployment: (deploymentId: string) => void;
}) {
  const [report, setReport] = useState<DeploymentReport | null>(null);
  const [error, setError] = useState<{ message: string; missing: boolean } | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState('');

  useEffect(() => {
    let current = true;
    setError(null);
    getReport(reportId).then(
      (r) => { if (current) setReport(r); },
      (e) => { if (current) setError({ message: e instanceof Error ? e.message : 'The report could not be loaded.', missing: e instanceof ApiError && [404, 422].includes(e.status) }); },
    );
    return () => { current = false; };
  }, [reportId, attempt]);

  const download = async () => {
    if (!report) return;
    setSaving(true);
    setSaveError('');
    try { await downloadReportPdf(report); } catch (e) { setSaveError(e instanceof ApiError ? e.message : 'The PDF could not be downloaded. Check your connection and try again.'); } finally { setSaving(false); }
  };

  return (
    <div className="page">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex min-w-0 items-center gap-3">
          <button type="button" onClick={onBack} className="btn btn-secondary btn-icon shrink-0" title="All reports" aria-label="All reports"><ArrowLeft size={16} /></button>
          <div className="min-w-0">
            <h1 className="page-title truncate">{report?.project ?? 'Report'}</h1>
            {report && <p className="page-subtitle mt-0.5">{isRollback(report.outcome) ? 'Rollback report' : 'Deployment report'}, {fullDate(report.created_at)}</p>}
          </div>
        </div>
        {report && (
          <div className="flex shrink-0 flex-wrap items-center gap-2">
            {report.deployment_id && <button type="button" onClick={() => onViewDeployment(report.deployment_id!)} className="btn btn-secondary">Open deployment</button>}
            <button type="button" onClick={() => void download()} disabled={saving} className="btn btn-primary">{saving ? <Loader2 size={16} className="animate-spin" /> : <Download size={16} />} Download PDF</button>
          </div>
        )}
      </div>
      {saveError && <ErrorBanner message={saveError} />}
      {error?.missing ? <div className="card"><EmptyState icon={FileX2} title="Report not found" description="It may belong to another organization, or its project was deleted." action={<button type="button" onClick={onBack} className="btn btn-secondary btn-sm">All reports</button>} /></div>
      : error ? <ErrorBanner message={error.message} action={<button type="button" onClick={() => setAttempt(attempt + 1)} className="btn btn-secondary btn-sm">Retry</button>} />
      : report ? <Body report={report} onMonitor={() => onMonitor(report.project_id, report.project)} />
      : <div className="card"><LoadingState label="Loading report…" /></div>}
    </div>
  );
}
