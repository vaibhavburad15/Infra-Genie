/** What each AWS service of one deployment costs a month, and how that is worked out. */
import { useEffect, useState } from 'react';
import { ArrowLeft, ArrowUpFromLine, CircleAlert, Container, Database, FileSearch, Globe, HardDrive, Layers, Lock, Network, PackageX, RefreshCw, Route, Server, Split, Zap, type LucideIcon } from 'lucide-react';
import { ApiError, getDeploymentCost, type DeploymentCost } from '@/api';
import { EmptyState, ErrorBanner, LoadingState } from '@/components/ui';
import { elapsed } from '@/components/monitoring/format';
import { usdRange } from '@/components/reports/outcome';

const ICON: Record<string, LucideIcon> = {
  fargate: Container, ec2: Server, documentdb: Database, rds: Database, redis: Zap, alb: Split, nat: Route, ip: Network,
  gateway: Lock, cloudfront: Globe, s3: HardDrive, ecr: Layers, cloudwatch: FileSearch, transfer: ArrowUpFromLine,
};

const money = (value: number) => value.toLocaleString('en-US', { style: 'currency', currency: 'USD' });
/** Small amounts are not shown as zero. */
const amount = (value: number | null) => (value == null ? 'Unknown' : value === 0 ? 'Free' : money(value));

function Tile({ label, value, note }: { label: string; value: string; note: string }) {
  return (
    <div className="card min-w-0 px-4 py-3">
      <p className="text-xs font-medium text-gray-500">{label}</p>
      <p className="mt-1 text-[22px] font-semibold leading-7 tabular-nums tracking-tight text-gray-900">{value}</p>
      <p className="text-[11px] leading-4 text-gray-500">{note}</p>
    </div>
  );
}

function Breakdown({ data, cost }: { data: DeploymentCost; cost: NonNullable<DeploymentCost['cost']> }) {
  const most = Math.max(...cost.services.map((s) => s.amount), 0.01);
  const share = (value: number) => {
    const percent = cost.total ? (100 * value) / cost.total : 0;
    return percent === 0 ? '0%' : percent < 1 ? '<1%' : `${Math.round(percent)}%`;
  };
  return (
    <>
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Tile label="Cost per month" value={money(cost.total)} note={`about ${money(cost.total / 30.4)} a day`} />
        <Tile label="Always billed" value={money(cost.fixed)} note="even when nobody visits" />
        <Tile label="Depends on use" value={money(cost.usage)} note="worked out for light use" />
        {data.so_far != null && data.created_at && <Tile label="Since it was created" value={`≈ ${money(data.so_far)}`} note={`${elapsed(data.created_at)}, always-billed part only`} />}
      </div>

      {cost.max_copies > cost.copies && (
        <p className="flex items-start gap-2.5 rounded-[10px] border border-line bg-info-bg px-4 py-3 text-sm text-info">
          <CircleAlert size={16} className="mt-0.5 shrink-0" />
          These amounts are for {cost.copies} {cost.copies === 1 ? 'copy' : 'copies'} of the app. In busy times it grows to at most {cost.max_copies} copies. All month long that would be {money(cost.max_total)}.
        </p>
      )}
      {cost.missing.length > 0 && <ErrorBanner message={`AWS lists no price for: ${cost.missing.join(', ')}. The total does not include it.`} />}

      <section className="card overflow-hidden">
        <div className="card-header"><h2 className="section-title">Cost by service</h2><span className="text-xs text-gray-500">per month, most expensive first</span></div>
        <table className="w-full text-left text-sm">
          <thead className="sr-only"><tr><th>Service and how its cost is worked out</th><th>Per month</th></tr></thead>
          {cost.services.map((s, n) => {
            const Icon = ICON[s.key] ?? Server;
            return (
              <tbody key={`${s.key}${n}`} className="border-t border-gray-100 first-of-type:border-t-0">
                <tr>
                  <td className="py-4 pl-5 pr-3">
                    <div className="flex items-center gap-3">
                      <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-primary-50 text-primary"><Icon size={17} /></span>
                      <div className="min-w-0 flex-1 sm:max-w-64"><p className="font-semibold text-gray-900">{s.name}</p><p className="text-[13px] leading-5 text-gray-500">{s.role}</p></div>
                      <div className="hidden min-w-0 flex-1 items-center gap-3 sm:flex">
                        <div className="h-2 min-w-0 flex-1" aria-hidden><div className="h-full rounded-r bg-primary" style={{ width: `${(100 * s.amount) / most}%` }} /></div>
                        <span className="w-10 text-right text-xs tabular-nums text-gray-500">{share(s.amount)}</span>
                      </div>
                    </div>
                  </td>
                  <td className="whitespace-nowrap py-4 pl-2 pr-5 text-right font-semibold tabular-nums text-gray-900">{amount(s.amount)}</td>
                </tr>
                {s.lines.map((l, i) => (
                    <tr key={l.label} className="align-top text-[13px]">
                      <td className={`w-full py-1 pl-[68px] pr-3 ${i === s.lines.length - 1 ? 'pb-4' : ''}`}>
                        <div className="sm:flex sm:gap-3">
                          <p className="text-gray-700 sm:w-56 sm:shrink-0">{l.label}{l.usage && <span className="ml-2 whitespace-nowrap text-xs text-gray-500">by use</span>}</p>
                          <p className="leading-5 tabular-nums text-gray-500">{l.formula}</p>
                        </div>
                      </td>
                      <td className="whitespace-nowrap py-1 pl-2 pr-5 text-right tabular-nums text-gray-600">{amount(l.amount)}</td>
                    </tr>
                ))}
              </tbody>
            );
          })}
          <tfoot><tr className="border-t border-gray-200 bg-gray-50 font-semibold text-gray-900"><td className="px-5 py-3.5">Total per month</td><td className="whitespace-nowrap py-3.5 pl-2 pr-5 text-right tabular-nums">{money(cost.total)}</td></tr></tfoot>
        </table>
        <p className="border-t border-gray-100 px-5 py-3 text-xs leading-5 text-gray-500">
          AWS's current list prices{data.region && ` for ${data.region}`}, for a month of 730 hours. Lines marked "by use" are worked out for light use and grow with your visitors.
          Taxes, discounts and AWS free credits are not included, so your AWS bill can differ.
        </p>
      </section>
    </>
  );
}

export default function CostBreakdown({ deploymentId, onBack, onViewDeployment }: { deploymentId: string; onBack: () => void; onViewDeployment: () => void }) {
  const [data, setData] = useState<DeploymentCost | null>(null);
  const [error, setError] = useState<{ message: string; missing: boolean } | null>(null);
  const [loading, setLoading] = useState(true);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let current = true;
    setLoading(true);
    getDeploymentCost(deploymentId).then(
      (d) => { if (current) { setData(d); setError(null); } },
      (e) => { if (current) setError({ message: e instanceof Error ? e.message : 'The cost could not be loaded.', missing: e instanceof ApiError && [404, 422].includes(e.status) }); },
    ).finally(() => { if (current) setLoading(false); });
    return () => { current = false; };
  }, [deploymentId, attempt]);
  const again = () => setAttempt((n) => n + 1);

  return (
    <div className="page">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex min-w-0 items-center gap-3">
          <button type="button" onClick={onBack} className="btn btn-secondary btn-icon shrink-0" title="All costs" aria-label="All costs"><ArrowLeft size={16} /></button>
          <div className="min-w-0">
            <h1 className="page-title truncate">{data ? `${data.project_name} cost` : 'Cost'}</h1>
            {data && <p className="page-subtitle mt-0.5"><span className="capitalize">{data.environment}</span>{data.region && `, ${data.region}`}</p>}
          </div>
        </div>
        {data && (
          <div className="flex shrink-0 flex-wrap items-center gap-2">
            <button type="button" onClick={onViewDeployment} className="btn btn-secondary">Open deployment</button>
            <button type="button" onClick={again} disabled={loading} className="btn btn-secondary btn-icon" title="Refresh" aria-label="Refresh"><RefreshCw size={16} className={loading ? 'animate-spin' : ''} /></button>
          </div>
        )}
      </div>
      {error && !error.missing && <ErrorBanner message={error.message} action={<button type="button" onClick={again} className="btn btn-secondary btn-sm">Retry</button>} />}
      {error?.missing ? <div className="card"><EmptyState icon={PackageX} title="Deployment not found" description="It may have been deleted, or it belongs to another organization." action={<button type="button" onClick={onBack} className="btn btn-secondary btn-sm">All costs</button>} /></div>
      : !data ? !error && <div className="card"><LoadingState label="Reading AWS prices…" /></div>
      : data.cost ? <Breakdown data={data} cost={data.cost} />
      : !data.in_aws ? <div className="card"><EmptyState icon={PackageX} title="Nothing is billed" description="This deployment has no resources in AWS, so it costs nothing." /></div>
      : (
        <>
          <ErrorBanner message={data.error ?? 'The cost of each service could not be read.'} action={<button type="button" onClick={again} disabled={loading} className="btn btn-secondary btn-sm">Retry</button>} />
          {data.estimate_high != null && (
            <section className="card px-5 py-4">
              <h2 className="section-title">Rough estimate from planning</h2>
              <p className="mt-1 text-[22px] font-semibold tabular-nums text-gray-900">{usdRange(data.estimate_low ?? 0, data.estimate_high)} <span className="text-sm font-normal text-gray-500">a month</span></p>
              <ul className="mt-2 list-disc space-y-1 pl-4 text-[13px] leading-5 text-gray-600">{data.assumptions.map((a) => <li key={a}>{a}</li>)}</ul>
            </section>
          )}
        </>
      )}
    </div>
  );
}
