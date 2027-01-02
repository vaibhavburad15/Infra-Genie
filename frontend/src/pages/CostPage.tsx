import { useEffect, useState } from 'react';
import { DollarSign, PackageX, ReceiptText, RefreshCw, Rocket, Server } from 'lucide-react';
import { getCostOverview, type CostDeployment, type CostOverview } from '@/api';
import CostBreakdown from '@/components/cost/CostBreakdown';
import AccountScans from '@/components/AccountScans';
import { usdRange } from '@/components/reports/outcome';
import { PageHeader, StatCard, EmptyState, LoadingState, ErrorBanner } from '@/components/ui';

const STATE: Record<CostDeployment['state'], { label: string; badge: string; note: string }> = {
  running:     { label: 'Running',     badge: 'badge-success', note: 'Deployed and in use.' },
  in_progress: { label: 'In progress', badge: 'badge-info',    note: 'Being created or removed right now.' },
  leftover:    { label: 'Left over',   badge: 'badge-warning', note: 'Did not finish, but its resources may still be billed. Open it and use Rollback to remove them.' },
  gone:        { label: 'Not in AWS',  badge: 'badge-neutral', note: 'The last scan no longer sees its main resources, so it is not counted. Open it and use Rollback to clear what is left.' },
  planned:     { label: 'Planned',     badge: 'badge-neutral', note: 'Waiting for approval. Nothing is billed yet.' },
};

const range = (low: number | null, high: number | null) =>
  high == null ? 'No estimate' : usdRange(low ?? 0, high);

const countHint = (n: number) => `${n} ${n === 1 ? 'deployment' : 'deployments'}, estimate`;

function CostList({ onOpen }: { onOpen: (deploymentId: string) => void }) {
  const [data, setData] = useState<CostOverview | null>(null);
  const [err, setErr] = useState('');
  const [loading, setLoading] = useState(true);

  const load = async () => {
    try { setLoading(true); setErr(''); setData(await getCostOverview()); }
    catch (e: any) { setErr(e.message || 'Failed to load costs'); }
    finally { setLoading(false); }
  };
  useEffect(() => { load(); }, []);

  const resources = data?.accounts.flatMap((a) => a.resources.map((r) => ({ ...r, account: a }))) ?? [];
  const scanned = data?.accounts.some((a) => a.discovered_at) ?? false;
  const total = (t: { count: number; low: number; high: number }) => (t.count ? range(t.low, t.high) : '$0');

  return (
    <div className="page">
      <PageHeader
        title="Cost Intelligence"
        description="What your deployments cost a month. Open one to see the cost of each AWS service."
        icon={DollarSign}
        actions={
          <button onClick={load} disabled={loading} className="btn btn-secondary btn-icon" title="Refresh" aria-label="Refresh">
            <RefreshCw size={16} className={loading ? 'animate-spin' : ''} />
          </button>
        }
      />

      {err && <ErrorBanner message={err} />}
      {loading && !data ? (
        <div className="card"><LoadingState label="Loading costs…" /></div>
      ) : data ? (
        <>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3 lg:gap-4">
            <StatCard label="Running, per month" value={total(data.totals.running)} icon={Rocket} tone="success" hint={countHint(data.totals.running.count)} />
            <StatCard label="Left over, per month" value={total(data.totals.leftover)} icon={PackageX} tone="warning" hint={countHint(data.totals.leftover.count)} />
            <StatCard label="Billed resources in AWS" value={scanned ? resources.length : '—'} icon={Server} tone="primary" hint="In the last scan" />
          </div>

          <section className="card overflow-hidden">
            <div className="card-header"><h2 className="section-title">Deployments</h2></div>
            {data.deployments.length === 0 ? (
              <EmptyState icon={ReceiptText} title="Nothing to show yet" description="Plan a deployment to see its estimated cost." />
            ) : (
              <ul className="divide-y divide-gray-100">
                {data.deployments.map((d) => (
                  <li key={d.id} className="flex flex-col gap-3 px-5 py-4 sm:flex-row sm:items-start">
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <p className="text-sm font-medium text-gray-800">{d.project_name}</p>
                        <span className={`badge ${STATE[d.state].badge}`}>{STATE[d.state].label}</span>
                        <span className="text-xs text-gray-500">{d.environment} · {d.region ?? 'no region'} · {d.id.slice(0, 8)}</span>
                      </div>
                      <p className="mt-1 text-[13px] leading-5 text-gray-600">{STATE[d.state].note}</p>
                      {d.assumptions.length > 0 && (
                        <details className="mt-1 text-xs text-gray-500">
                          <summary className="cursor-pointer select-none hover:text-gray-700">What this amount is based on</summary>
                          <ul className="mt-1 list-disc space-y-0.5 pl-5 leading-5">
                            {d.assumptions.map((a, i) => <li key={i}>{a}</li>)}
                          </ul>
                        </details>
                      )}
                    </div>
                    <div className="flex shrink-0 items-center gap-4 sm:justify-end">
                      <p className={`text-sm font-semibold tabular-nums ${d.state === 'gone' ? 'text-gray-400 line-through' : 'text-gray-900'}`}>
                        {range(d.monthly_usd_low, d.monthly_usd_high)}
                      </p>
                      {d.state !== 'planned' && (
                        <button onClick={() => onOpen(d.id)} className="btn btn-secondary btn-sm" aria-label={`Open the cost of ${d.project_name}`}>Open</button>
                      )}
                    </div>
                  </li>
                ))}
              </ul>
            )}
            <p className="border-t border-gray-100 px-5 py-3 text-xs leading-5 text-gray-500">
              Estimates in US dollars, not your AWS bill. Real charges depend on traffic and storage.
              See AWS Billing for the exact amount.
            </p>
          </section>

          <section className="card overflow-hidden">
            <div className="card-header"><h2 className="section-title">Billed resources in AWS</h2></div>
            {resources.length === 0 ? (
              <EmptyState
                icon={Server}
                title={scanned ? 'No billed resources found' : 'No scan yet'}
                description={scanned
                  ? 'The last scan found no servers, databases, load balancers, NAT gateways, clusters, images or buckets.'
                  : 'Scan an AWS account below to list what it is running.'}
              />
            ) : (
              <ul className="divide-y divide-gray-100">
                {resources.map((r, i) => (
                  <li key={i} className="flex flex-wrap items-center justify-between gap-3 px-5 py-3">
                    <div className="min-w-0">
                      <p className="break-all text-sm font-medium text-gray-800">{r.name}</p>
                      <p className="text-xs text-gray-500">
                        {[r.type, r.detail, `${r.account.account_id} · ${r.account.region}`, r.note].filter(Boolean).join(' · ')}
                      </p>
                    </div>
                    <span className={`badge ${r.leftover ? 'badge-warning' : 'badge-neutral'}`}>
                      {r.leftover ? `Left over from ${r.project_name}` : r.project_name ?? 'Not from InfraGenie'}
                    </span>
                  </li>
                ))}
              </ul>
            )}
            <p className="border-t border-gray-100 px-5 py-3 text-xs leading-5 text-gray-500">
              Scans cover one region per account. Containers, disks, IP addresses, logs and CloudFront are not listed.
            </p>
          </section>

          <AccountScans accounts={data.accounts} onScanned={load} />
        </>
      ) : null}
    </div>
  );
}

export default function CostPage({ deploymentId, onOpen, onBack, onViewResults }: {
  deploymentId?: string; onOpen: (deploymentId: string) => void; onBack: () => void; onViewResults: (deploymentId: string) => void;
}) {
  return deploymentId
    ? <CostBreakdown key={deploymentId} deploymentId={deploymentId} onBack={onBack} onViewDeployment={() => onViewResults(deploymentId)} />
    : <CostList onOpen={onOpen} />;
}
