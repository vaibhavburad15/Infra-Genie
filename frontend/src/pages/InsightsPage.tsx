import { useEffect, useState } from 'react';
import { CheckCircle2, CircleAlert, Lightbulb, ListChecks, RefreshCw, Rocket } from 'lucide-react';
import { getInsightsOverview, type InsightStep, type InsightsOverview } from '@/api';
import { PageHeader, StatCard, EmptyState, LoadingState, ErrorBanner } from '@/components/ui';

const PRIORITY: Record<InsightStep['priority'], { label: string; badge: string }> = {
  now:   { label: 'Do now', badge: 'badge-danger' },
  soon:  { label: 'Soon',   badge: 'badge-warning' },
  later: { label: 'Later',  badge: 'badge-neutral' },
};

export default function InsightsPage({ onNavigate, onViewResults }: {
  onNavigate: (page: InsightStep['page']) => void;
  onViewResults: (deploymentId: string) => void;
}) {
  const [data, setData] = useState<InsightsOverview | null>(null);
  const [err, setErr] = useState('');
  const [loading, setLoading] = useState(true);

  const load = async () => {
    try { setLoading(true); setErr(''); setData(await getInsightsOverview()); }
    catch (e: any) { setErr(e.message || 'Failed to load insights'); }
    finally { setLoading(false); }
  };
  useEffect(() => { load(); }, []);

  const failures = data?.causes.reduce((n, c) => n + c.count, 0) ?? 0;
  const open = data?.causes.filter((c) => !c.passed).length ?? 0;

  return (
    <div className="page">
      <PageHeader
        title="AI Insights"
        description="What to do next, and why your deployments failed."
        icon={Lightbulb}
        actions={
          <button onClick={load} disabled={loading} className="btn btn-secondary btn-icon" title="Refresh" aria-label="Refresh">
            <RefreshCw size={16} className={loading ? 'animate-spin' : ''} />
          </button>
        }
      />

      {err && <ErrorBanner message={err} />}
      {loading && !data ? (
        <div className="card"><LoadingState label="Loading insights…" /></div>
      ) : data ? (
        <>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3 lg:gap-4">
            <StatCard label="Things to do" value={data.steps.length} icon={ListChecks} tone="primary" />
            <StatCard label="Unsolved failure causes" value={open} icon={CircleAlert} tone="danger" />
            <StatCard label="Failed deployments" value={failures} icon={Rocket} tone="neutral" hint="All time" />
          </div>

          <section className="card overflow-hidden">
            <div className="card-header"><h2 className="section-title">What to do next</h2></div>
            {data.steps.length === 0 ? (
              <EmptyState icon={CheckCircle2} title="Nothing needs your attention" description="New problems will show up here." />
            ) : (
              <ul className="divide-y divide-gray-100">
                {data.steps.map((s, i) => (
                  <li key={i} className="flex flex-col gap-3 px-5 py-4 sm:flex-row sm:items-start sm:gap-4">
                    <div className="w-16 shrink-0"><span className={`badge ${PRIORITY[s.priority].badge}`}>{PRIORITY[s.priority].label}</span></div>
                    <div className="min-w-0 flex-1">
                      <p className="break-words text-sm font-medium text-gray-800">{s.title}</p>
                      <p className="mt-1 break-words text-[13px] leading-5 text-gray-600">{s.detail}</p>
                    </div>
                    <button
                      onClick={() => (s.deployment_id ? onViewResults(s.deployment_id) : onNavigate(s.page))}
                      className="btn btn-secondary btn-sm shrink-0 self-start"
                    >
                      {s.action}
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section className="card overflow-hidden">
            <div className="card-header"><h2 className="section-title">Why deployments failed</h2></div>
            {data.causes.length === 0 ? (
              <EmptyState icon={Rocket} title="No failed deployments" description="When a deployment fails, the reason and the fix appear here." />
            ) : (
              <ul className="divide-y divide-gray-100">
                {data.causes.map((c) => (
                  <li key={c.deployment_id} className="flex flex-col gap-3 px-5 py-4 sm:flex-row sm:items-start sm:gap-4">
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <p className="text-sm font-medium text-gray-800">{c.title}</p>
                        <span className={`badge ${c.passed ? 'badge-neutral' : 'badge-danger'}`}>{c.passed ? 'Past' : 'Unsolved'}</span>
                        {c.count > 1 && <span className="badge badge-warning">{c.count} times</span>}
                      </div>
                      <p className="mt-0.5 text-xs text-gray-500">
                        {c.projects.join(', ')}{c.last_seen && ` · last seen ${new Date(c.last_seen).toLocaleDateString()}`}
                      </p>
                      <p className="mt-1.5 break-words text-[13px] leading-5 text-gray-600">{c.reason}</p>
                      <p className="mt-1 break-words text-[13px] leading-5 text-gray-700"><span className="font-medium">Fix:</span> {c.fix}</p>
                    </div>
                    <button onClick={() => onViewResults(c.deployment_id)} className="btn btn-secondary btn-sm shrink-0 self-start">
                      {c.count > 1 ? 'Open latest' : 'Open'}
                    </button>
                  </li>
                ))}
              </ul>
            )}
            <p className="border-t border-gray-100 px-5 py-3 text-xs leading-5 text-gray-500">
              "Past" means a newer deployment got beyond this step. This page uses your saved deployments and scans,
              so it works even when the AI model server is off.
            </p>
          </section>
        </>
      ) : null}
    </div>
  );
}
