import { Activity, ArrowLeft, ChevronRight, FolderGit2, RefreshCw } from 'lucide-react';
import { listMonitoredProjects, type MonitorStatus, type MonitoredProjectRow } from '@/api';
import { PageHeader, EmptyState, LoadingState, ErrorBanner } from '@/components/ui';
import ProjectMonitor from '@/components/monitoring/ProjectMonitor';
import { STATUS, elapsed, millis, percent } from '@/components/monitoring/format';
import { usePolled } from '@/components/monitoring/usePolled';

/** Projects that need attention come first. */
const ORDER: MonitorStatus[] = ['down', 'unknown', 'pending', 'up', 'not_deployed'];

function Row({ project, onOpen }: { project: MonitoredProjectRow; onOpen: () => void }) {
  const s = STATUS[project.status];
  const down = project.parts.filter((p) => p.status === 'down').map((p) => p.label);
  return (
    <tr onClick={onOpen} className="cursor-pointer border-t border-gray-100 transition-colors hover:bg-gray-50">
      <td className="px-5 py-3.5">
        <button type="button" className="text-left font-medium text-gray-900 hover:underline" onClick={(e) => { e.stopPropagation(); onOpen(); }}>{project.name}</button>
        {project.region && <p className="text-xs text-gray-500"><span className="capitalize">{project.environment}</span>, {project.region}</p>}
      </td>
      <td className="px-3 py-3.5">
        <span className={`badge ${s.badge}`}><span className={`h-1.5 w-1.5 rounded-full ${s.dot}`} />{s.label}{project.status === 'down' && project.since ? ` for ${elapsed(project.since)}` : ''}</span>
        {down.length > 0 && project.parts.length > 1 && <p className="mt-1 text-xs text-gray-500">{down.join(' and ')}</p>}
      </td>
      <td className="hidden px-3 py-3.5 text-right tabular-nums text-gray-800 sm:table-cell">{percent(project.uptime_24h)}</td>
      <td className="hidden px-3 py-3.5 text-right tabular-nums text-gray-800 sm:table-cell">{millis(project.response_ms)}</td>
      <td className="w-10 pr-4 text-gray-400"><ChevronRight size={16} /></td>
    </tr>
  );
}

function ProjectList({ onOpen }: { onOpen: (projectId: string, name: string) => void }) {
  const { data, error, loading, reload } = usePolled('all', listMonitoredProjects, 30);
  const sorted = data && [...data].sort((a, b) => ORDER.indexOf(a.status) - ORDER.indexOf(b.status));
  return (
    <div className="page">
      <PageHeader
        title="Monitoring"
        description="Every deployed project is checked from outside AWS every 30 seconds. Open one to see its status, charts and logs."
        icon={Activity}
        actions={
          <button onClick={() => void reload()} disabled={loading} className="btn btn-secondary btn-icon" title="Refresh" aria-label="Refresh">
            <RefreshCw size={16} className={loading ? 'animate-spin' : ''} />
          </button>
        }
      />
      {error && <ErrorBanner message={error} />}
      {!sorted ? (!error && <div className="card"><LoadingState label="Loading projects…" /></div>) : sorted.length === 0 ? (
        <div className="card"><EmptyState icon={FolderGit2} title="No projects yet" description="Create a project and deploy it. Its monitoring then appears here by itself." /></div>
      ) : (
        <div className="card overflow-hidden">
          <table className="w-full text-left text-sm">
            <thead className="bg-gray-50 text-xs text-gray-500">
              <tr>
                <th className="px-5 py-2.5 font-medium">Project</th>
                <th className="px-3 py-2.5 font-medium">Status</th>
                <th className="hidden px-3 py-2.5 text-right font-medium sm:table-cell">Uptime 24 h</th>
                <th className="hidden px-3 py-2.5 text-right font-medium sm:table-cell">Response time</th>
                <th><span className="sr-only">Open</span></th>
              </tr>
            </thead>
            <tbody>{sorted.map((p) => <Row key={p.id} project={p} onOpen={() => onOpen(p.id, p.name)} />)}</tbody>
          </table>
        </div>
      )}
    </div>
  );
}

export default function MonitoringPage({ projectId, projectName, onOpen, onBack }: {
  projectId?: string; projectName?: string; onOpen: (projectId: string, name: string) => void; onBack: () => void;
}) {
  const names = usePolled(projectName ? 'known' : `name/${projectId ?? ''}`, async () => (projectId && !projectName ? listMonitoredProjects() : []), 3600);
  if (!projectId) return <ProjectList onOpen={onOpen} />;
  return (
    <div className="page">
      <div className="flex items-center gap-3">
        <button type="button" onClick={onBack} className="btn btn-secondary btn-sm btn-icon shrink-0" aria-label="Back to all projects" title="Back to all projects"><ArrowLeft size={16} /></button>
        <div className="min-w-0">
          <h1 className="page-title truncate">{projectName ?? names.data?.find((p) => p.id === projectId)?.name ?? 'Project'}</h1>
          <p className="page-subtitle">Live monitoring</p>
        </div>
      </div>
      <ProjectMonitor key={projectId} projectId={projectId} />
    </div>
  );
}
