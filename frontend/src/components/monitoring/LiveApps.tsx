/** Links to the apps that are running right now. */
import { useState } from 'react';
import { ExternalLink, Globe, Rocket } from 'lucide-react';
import type { MonitoredProjectRow } from '@/api';
import { CopyButton } from '@/components/project-details/shared';
import { EmptyState, ErrorBanner, LoadingState } from '@/components/ui';
import { STATUS, elapsed } from './format';

const SHOWN = 5;

/** The address people open: the website, or the app itself when it has no separate website. */
export const appLink = (project?: MonitoredProjectRow): string | undefined =>
  (project?.parts.find((p) => p.key === 'frontend') ?? project?.parts[0])?.url;

export function OpenAppLink({ url, name, primary = false }: { url: string; name: string; primary?: boolean }) {
  return (
    <a href={url} target="_blank" rel="noopener noreferrer" className={`btn btn-sm ${primary ? 'btn-primary' : 'btn-secondary'}`} title={url} aria-label={`Open ${name} in a new tab`}>
      <ExternalLink size={14} /> Open app
    </a>
  );
}

function LiveApp({ project, url, onMonitor }: { project: MonitoredProjectRow; url: string; onMonitor: () => void }) {
  const s = STATUS[project.status];
  const down = project.status === 'down';
  return (
    <li className="flex flex-wrap items-center gap-x-4 gap-y-3 px-5 py-4">
      <div className="flex min-w-0 flex-1 basis-72 items-start gap-3">
        <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-primary-50 text-primary"><Globe size={17} /></div>
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
            <p className="truncate text-sm font-semibold text-gray-900">{project.name}</p>
            <span className={`badge ${s.badge}`} title={project.reason ?? undefined}>
              <span className={`h-1.5 w-1.5 rounded-full ${s.dot}`} />{s.label}{down && project.since ? ` for ${elapsed(project.since)}` : ''}
            </span>
          </div>
          <a href={url} target="_blank" rel="noopener noreferrer" className="block truncate text-[13px] leading-6 text-info hover:underline">{url.replace(/^https?:\/\//, '')}</a>
          <p className="text-xs text-gray-500">
            <span className="capitalize">{project.environment}</span>{project.region && `, ${project.region}`}
            <span aria-hidden="true" className="mx-1.5">·</span>
            <button type="button" onClick={onMonitor} className="font-medium text-info hover:underline">View monitoring</button>
          </p>
          {down && project.reason && <p className="mt-1 text-[13px] text-danger">{project.reason}</p>}
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <CopyButton text={url} label="Copy link" />
        <OpenAppLink url={url} name={project.name} primary />
      </div>
    </li>
  );
}

export default function LiveApps({ projects, error, onMonitor, onDeploy }: {
  projects?: MonitoredProjectRow[]; error?: string; onMonitor: (projectId: string, name: string) => void; onDeploy: () => void;
}) {
  const [all, setAll] = useState(false);
  const live = (projects ?? []).flatMap((project) => {
    const url = appLink(project);
    return url ? [{ project, url }] : [];
  });
  // Without any project there is nothing to deploy yet; the page already says how to start.
  if (projects?.length === 0) return null;
  return (
    <section className="card overflow-hidden">
      <div className="card-header"><h2 className="section-title">Live applications</h2>{live.length > 0 && <span className="text-xs text-gray-500">{live.length} live</span>}</div>
      {error && <div className="px-5 py-3"><ErrorBanner message={`The live applications could not be updated. ${error}`} /></div>}
      {!projects ? !error && <LoadingState />
      : live.length === 0 ? (
        <EmptyState icon={Rocket} title="No live applications yet" description="Deploy a project and the link to open it appears here."
          action={<button type="button" onClick={onDeploy} className="btn btn-primary btn-sm">Go to Deployments</button>} />
      ) : (
        <>
          <ul className="divide-y divide-gray-100">
            {(all ? live : live.slice(0, SHOWN)).map(({ project, url }) => (
              <LiveApp key={project.id} project={project} url={url} onMonitor={() => onMonitor(project.id, project.name)} />
            ))}
          </ul>
          {live.length > SHOWN && (
            <div className="border-t border-gray-100 px-5 py-2.5">
              <button type="button" onClick={() => setAll(!all)} className="btn btn-ghost btn-sm">{all ? 'Show fewer' : `Show all ${live.length}`}</button>
            </div>
          )}
        </>
      )}
    </section>
  );
}
