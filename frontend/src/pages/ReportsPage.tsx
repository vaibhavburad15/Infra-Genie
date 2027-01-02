import { useState } from 'react';
import { ChevronRight, FileText, RefreshCw, SearchX } from 'lucide-react';
import { listReports, timeAgo, type ReportOutcome, type ReportRow } from '@/api';
import { PageHeader, EmptyState, LoadingState, ErrorBanner } from '@/components/ui';
import ReportView from '@/components/reports/ReportView';
import { OUTCOME, fullDate, usdRange } from '@/components/reports/outcome';
import { duration } from '@/components/monitoring/format';
import { usePolled } from '@/components/monitoring/usePolled';

const FILTERS: { key: string; label: string; outcomes: ReportOutcome[] }[] = [
  { key: 'all', label: 'All', outcomes: Object.keys(OUTCOME) as ReportOutcome[] },
  { key: 'deployed', label: 'Deployed', outcomes: ['deployed', 'checks_failed'] },
  { key: 'failed', label: 'Failed', outcomes: ['failed', 'rollback_failed'] },
  { key: 'rollbacks', label: 'Rollbacks', outcomes: ['rolled_back', 'rollback_failed'] },
];

function Row({ report, onOpen }: { report: ReportRow; onOpen: () => void }) {
  const o = OUTCOME[report.outcome];
  return (
    <tr onClick={onOpen} className="cursor-pointer border-t border-gray-100 transition-colors hover:bg-gray-50">
      <td className="px-5 py-3.5">
        <button type="button" className="text-left font-medium text-gray-900 hover:underline" onClick={(e) => { e.stopPropagation(); onOpen(); }}>{report.project}</button>
        <p className="text-xs text-gray-500"><span className="capitalize">{report.environment}</span>{report.region && `, ${report.region}`}</p>
      </td>
      <td className="px-3 py-3.5">
        <span className={`badge ${o.badge}`}><span className={`h-1.5 w-1.5 rounded-full ${o.dot}`} />{o.label}</span>
        <p className="mt-1 text-xs text-gray-500 md:hidden">{timeAgo(report.created_at)}</p>
      </td>
      <td className="hidden whitespace-nowrap px-3 py-3.5 tabular-nums text-gray-600 md:table-cell" title={timeAgo(report.created_at)}>{fullDate(report.created_at)}</td>
      <td className="hidden whitespace-nowrap px-3 py-3.5 text-right tabular-nums text-gray-800 lg:table-cell">{report.duration_seconds == null ? '—' : duration(report.duration_seconds * 1000)}</td>
      <td className="hidden px-3 py-3.5 text-right tabular-nums text-gray-800 lg:table-cell">{report.resources == null ? '—' : report.outcome.startsWith('roll') ? `${report.resources} removed` : report.resources}</td>
      <td className="hidden whitespace-nowrap px-3 py-3.5 text-right tabular-nums text-gray-800 md:table-cell">{report.cost_high == null ? '—' : usdRange(report.cost_low ?? 0, report.cost_high)}</td>
      <td className="w-10 pr-4 text-gray-400"><ChevronRight size={16} /></td>
    </tr>
  );
}

function ReportList({ onOpen, onDeploy }: { onOpen: (reportId: string) => void; onDeploy: () => void }) {
  const { data, error, loading, reload } = usePolled('reports', listReports, 60);
  const [filter, setFilter] = useState('all');
  const [project, setProject] = useState('');
  const projects = [...new Map((data ?? []).map((r) => [r.project_id, r.project]))];
  const mine = (data ?? []).filter((r) => !project || r.project_id === project);
  const shown = mine.filter((r) => FILTERS.find((f) => f.key === filter)!.outcomes.includes(r.outcome));
  return (
    <div className="page">
      <PageHeader
        title="Reports"
        description="Every deployment and rollback gets a report by itself when it ends. Open one to read it or save it as a PDF."
        icon={FileText}
        actions={
          <button onClick={() => void reload()} disabled={loading} className="btn btn-secondary btn-icon" title="Refresh" aria-label="Refresh">
            <RefreshCw size={16} className={loading ? 'animate-spin' : ''} />
          </button>
        }
      />
      {error && <ErrorBanner message={error} action={<button type="button" onClick={() => void reload()} className="btn btn-secondary btn-sm">Retry</button>} />}
      {!data ? (!error && <div className="card"><LoadingState label="Loading reports…" /></div>) : data.length === 0 ? (
        <div className="card"><EmptyState icon={FileText} title="No reports yet" description="Deploy a project. Its report then appears here by itself, with the cost, security and health checks of that deployment."
          action={<button type="button" onClick={onDeploy} className="btn btn-primary btn-sm">Go to Deployments</button>} /></div>
      ) : (
        <>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex flex-wrap gap-1 rounded-[10px] border border-line bg-surface p-1" role="group" aria-label="Show reports">
              {FILTERS.map((f) => (
                <button key={f.key} type="button" aria-pressed={filter === f.key} onClick={() => setFilter(f.key)}
                  className={`rounded-md px-3 py-1 text-[13px] font-medium transition-colors ${filter === f.key ? 'bg-primary-50 text-primary' : 'text-gray-600 hover:bg-gray-50'}`}>
                  {f.label} <span className="tabular-nums opacity-70">{mine.filter((r) => f.outcomes.includes(r.outcome)).length}</span>
                </button>
              ))}
            </div>
            {projects.length > 1 && (
              <select value={project} onChange={(e) => setProject(e.target.value)} className="input w-auto max-w-full" aria-label="Project">
                <option value="">All projects</option>
                {projects.map(([id, name]) => <option key={id} value={id}>{name}</option>)}
              </select>
            )}
          </div>
          <div className="card overflow-hidden">
            {shown.length === 0 ? <EmptyState icon={SearchX} title="No reports match" description="Choose another result or project." /> : (
              <table className="w-full text-left text-sm">
                <thead className="bg-gray-50 text-xs text-gray-500">
                  <tr>
                    <th className="px-5 py-2.5 font-medium">Project</th>
                    <th className="px-3 py-2.5 font-medium">Result</th>
                    <th className="hidden px-3 py-2.5 font-medium md:table-cell">Finished</th>
                    <th className="hidden px-3 py-2.5 text-right font-medium lg:table-cell">Duration</th>
                    <th className="hidden px-3 py-2.5 text-right font-medium lg:table-cell">AWS resources</th>
                    <th className="hidden px-3 py-2.5 text-right font-medium md:table-cell">Est. monthly cost</th>
                    <th><span className="sr-only">Open</span></th>
                  </tr>
                </thead>
                <tbody>{shown.map((r) => <Row key={r.id} report={r} onOpen={() => onOpen(r.id)} />)}</tbody>
              </table>
            )}
          </div>
        </>
      )}
    </div>
  );
}

export default function ReportsPage({ reportId, onOpen, onBack, onMonitor, onViewDeployment, onDeploy }: {
  reportId?: string; onOpen: (reportId: string) => void; onBack: () => void; onMonitor: (projectId: string, name: string) => void;
  onViewDeployment: (deploymentId: string) => void; onDeploy: () => void;
}) {
  return reportId
    ? <ReportView key={reportId} reportId={reportId} onBack={onBack} onMonitor={onMonitor} onViewDeployment={onViewDeployment} />
    : <ReportList onOpen={onOpen} onDeploy={onDeploy} />;
}
