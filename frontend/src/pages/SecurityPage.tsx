import { useEffect, useState } from 'react';
import { AlertOctagon, AlertTriangle, ChevronDown, Info, RefreshCw, Shield, ShieldCheck, TriangleAlert } from 'lucide-react';
import { getSecurityOverview, type SecurityChecklist, type SecurityOverview, type SecuritySeverity } from '@/api';
import AccountScans from '@/components/AccountScans';
import { PageHeader, StatCard, EmptyState, LoadingState, ErrorBanner } from '@/components/ui';

const SEVERITY_BADGE: Record<SecuritySeverity, string> = {
  critical: 'badge-danger',
  high: 'badge-danger',
  medium: 'badge-warning',
  low: 'badge-neutral',
};

export default function SecurityPage() {
  const [data, setData] = useState<SecurityOverview | null>(null);
  const [err, setErr] = useState('');
  const [loading, setLoading] = useState(true);

  const load = async () => {
    try { setLoading(true); setErr(''); setData(await getSecurityOverview()); }
    catch (e: any) { setErr(e.message || 'Failed to load security findings'); }
    finally { setLoading(false); }
  };
  useEffect(() => { load(); }, []);

  const count = (s: SecuritySeverity) => data?.findings.filter((f) => f.severity === s).length ?? 0;
  const scanned = data?.accounts.some((a) => a.discovered_at) ?? false;

  return (
    <div className="page">
      <PageHeader
        title="Security"
        description="Problems found in your AWS accounts, and an AI checklist for each project."
        icon={Shield}
        actions={
          <button onClick={load} disabled={loading} className="btn btn-secondary btn-icon" title="Refresh" aria-label="Refresh">
            <RefreshCw size={16} className={loading ? 'animate-spin' : ''} />
          </button>
        }
      />

      {err && <ErrorBanner message={err} />}
      {loading && !data ? (
        <div className="card"><LoadingState label="Loading findings…" /></div>
      ) : data ? (
        <>
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4 lg:gap-4">
            <StatCard label="Critical" value={scanned ? count('critical') : '—'} icon={AlertOctagon} tone="danger" />
            <StatCard label="High" value={scanned ? count('high') : '—'} icon={AlertTriangle} tone="danger" />
            <StatCard label="Medium" value={scanned ? count('medium') : '—'} icon={TriangleAlert} tone="warning" />
            <StatCard label="Low" value={scanned ? count('low') : '—'} icon={Info} tone="neutral" />
          </div>

          <section className="card overflow-hidden">
            <div className="card-header"><h2 className="section-title">Problems in AWS</h2></div>
            {!scanned ? (
              <EmptyState icon={Shield} title="No scan yet" description="Scan an AWS account below to check it for problems." />
            ) : data.findings.length === 0 ? (
              <EmptyState icon={ShieldCheck} title="No problems found" description="The last scan found none of the problems this page checks for." />
            ) : (
              <ul className="divide-y divide-gray-100">
                {data.findings.map((f, i) => (
                  <li key={i} className="flex flex-col gap-2 px-5 py-4 sm:flex-row sm:gap-4">
                    <div className="w-20 shrink-0"><span className={`badge capitalize ${SEVERITY_BADGE[f.severity]}`}>{f.severity}</span></div>
                    <div className="min-w-0 flex-1">
                      <p className="text-sm font-medium text-gray-800">{f.title}</p>
                      <p className="break-words text-xs text-gray-500">{f.resource_type} {f.resource} · {f.account_id} · {f.region}</p>
                      <p className="mt-1.5 text-[13px] leading-5 text-gray-600">{f.detail}</p>
                      <p className="mt-1 text-[13px] leading-5 text-gray-700"><span className="font-medium">Fix:</span> {f.fix}</p>
                    </div>
                  </li>
                ))}
              </ul>
            )}
            <p className="border-t border-gray-100 px-5 py-3 text-xs leading-5 text-gray-500">
              Checks open ports, public or unencrypted databases, public Kubernetes APIs and image scanning, in each
              account's own region. It does not check IAM permissions, public S3 buckets, HTTPS, or your code and its packages.
            </p>
          </section>

          <AccountScans accounts={data.accounts} onScanned={load} />

          <section className="card overflow-hidden">
            <div className="card-header"><h2 className="section-title">Project checklists</h2></div>
            <p className="px-5 pt-3 text-xs leading-5 text-gray-500">
              Written by AI from each project's languages and frameworks. Treat it as advice: nothing here has been tested against your code.
            </p>
            {data.projects.length === 0 ? (
              <EmptyState icon={ShieldCheck} title="No checklists yet" description="Analyze a project to create one." />
            ) : (
              <ul className="mt-2 divide-y divide-gray-100">
                {data.projects.map((p) => <Checklist key={p.id} project={p} />)}
              </ul>
            )}
          </section>
        </>
      ) : null}
    </div>
  );
}

function Checklist({ project }: { project: SecurityChecklist }) {
  const [open, setOpen] = useState(false);
  const items = project.sections.reduce((n, s) => n + s.items.length, 0);
  return (
    <li>
      <button
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="flex w-full items-center justify-between gap-3 px-5 py-3 text-left hover:bg-gray-50"
      >
        <span className="truncate text-sm font-medium text-gray-800">{project.name}</span>
        <span className="flex shrink-0 items-center gap-2 text-xs text-gray-500">
          {project.error ? 'Not available' : items > 0 ? `${items} items` : 'View'}
          <ChevronDown size={16} className={`transition-transform ${open ? 'rotate-180' : ''}`} />
        </span>
      </button>
      {open && (
        <div className="space-y-4 px-5 pb-5">
          {project.error && <p className="text-[13px] text-gray-600">{project.error}</p>}
          {project.text && <p className="whitespace-pre-wrap break-words text-[13px] leading-5 text-gray-600">{project.text}</p>}
          {project.sections.map((s, i) => (
            <div key={i}>
              <h3 className="text-[13px] font-semibold text-gray-800">{s.title}</h3>
              <ul className="mt-1 list-disc space-y-1 pl-5 text-[13px] leading-5 text-gray-600">
                {s.items.map((item, j) => <li key={j} className="break-words">{item}</li>)}
              </ul>
            </div>
          ))}
        </div>
      )}
    </li>
  );
}
