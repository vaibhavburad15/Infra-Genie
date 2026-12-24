/**
 * Pipelines: the GitHub Actions continuous-deployment pipelines Infra Genie
 * set up, with their pull request, AWS role and recent workflow runs (read
 * from the GitHub API).
 */
import { useCallback, useEffect, useState } from 'react';
import {
  AlertTriangle, CheckCircle2, ChevronDown, ChevronRight, ExternalLink, GitBranch, GitPullRequest,
  Loader2, RefreshCw, Rocket, ShieldCheck, XCircle,
} from 'lucide-react';
import { EmptyState, LoadingState, PageHeader, StatCard } from '@/components/ui';
import { CIRunsList, CIStatusBadge, GitHubConnect, usePipelineRuns } from '@/components/ContinuousDeployment';
import { listCIPipelines, listRecentCIRuns, type CIPipeline, type CIRun } from '@/api';

function PipelineCard({ pipeline, onViewResults }: {
  pipeline: CIPipeline; onViewResults?: (deploymentId: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const { runs, error, loading, reload, enabled } = usePipelineRuns(open ? pipeline : null);
  const roleReady = pipeline.role.status === 'ready' && !pipeline.role.stale;

  return (
    <div className="card overflow-hidden">
      <div className="flex flex-wrap items-start gap-3 px-5 py-4">
        <div className="hidden h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-primary-50 text-primary sm:flex">
          <GitBranch size={17} />
        </div>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <p className="font-semibold text-gray-800">{pipeline.project_name || 'Project'}</p>
            <CIStatusBadge status={pipeline.status} />
          </div>
          <p className="mt-0.5 text-xs text-gray-500">
            {pipeline.repo ? (
              <a href={`https://github.com/${pipeline.repo}`} target="_blank" rel="noopener noreferrer" className="hover:text-primary hover:underline">
                {pipeline.repo}
              </a>
            ) : 'No repository set'}
            {pipeline.branch ? <> · <span className="font-mono">{pipeline.branch}</span></> : null}
            {pipeline.workflow_path ? <> · <span className="font-mono">{pipeline.workflow_path}</span></> : null}
          </p>
          <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-gray-600">
            <span className="inline-flex items-center gap-1">
              {roleReady ? <ShieldCheck size={12} className="text-emerald-600" /> : <AlertTriangle size={12} className="text-amber-600" />}
              {roleReady ? 'AWS role ready' : pipeline.role.stale ? 'AWS role trusts another repo/branch' : 'AWS role not created'}
            </span>
            {pipeline.pr ? (
              <a href={pipeline.pr.url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-primary hover:underline">
                <GitPullRequest size={12} /> PR #{pipeline.pr.number} ({pipeline.pr.state})
              </a>
            ) : <span className="inline-flex items-center gap-1"><GitPullRequest size={12} /> No pull request</span>}
            <span>{pipeline.targets.filter((t) => t.deployable).map((t) => `${t.component} (${t.kind})`).join(', ') || 'No deploy jobs'}</span>
          </div>
          {pipeline.error && <p className="mt-2 text-xs text-red-600 line-clamp-2">{pipeline.error}</p>}
        </div>
        <div className="flex items-center gap-2">
          {onViewResults && (
            <button className="btn btn-secondary btn-sm" onClick={() => onViewResults(pipeline.deployment_id)}>
              Manage
            </button>
          )}
          <button className="btn btn-ghost btn-sm" onClick={() => setOpen(!open)} disabled={!pipeline.pr}
            title={pipeline.pr ? 'Show workflow runs' : 'Runs appear after the pull request is opened'}>
            {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />} Runs
          </button>
        </div>
      </div>
      {open && enabled && (
        <div className="border-t border-gray-100 px-5 py-2">
          <div className="flex items-center justify-between">
            <p className="text-[11px] uppercase tracking-wider text-gray-500">Workflow runs</p>
            <button className="btn btn-ghost btn-icon btn-sm" onClick={() => void reload()} title="Refresh">
              {loading ? <Loader2 size={13} className="animate-spin" /> : <RefreshCw size={13} />}
            </button>
          </div>
          {error && <p className="text-xs text-amber-700">{error}</p>}
          <CIRunsList runs={runs} empty={pipeline.pr?.state === 'merged'
            ? 'No runs yet. Push to the branch or start it from the Actions tab.'
            : 'Runs appear after the pull request is merged.'} />
        </div>
      )}
    </div>
  );
}

export default function PipelinesPage({ onViewResults }: { onViewResults?: (deploymentId: string) => void }) {
  const [pipelines, setPipelines] = useState<CIPipeline[] | null>(null);
  const [runs, setRuns] = useState<CIRun[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [p, r] = await Promise.all([listCIPipelines(), listRecentCIRuns(30).catch(() => [] as CIRun[])]);
      setPipelines(p); setRuns(r); setError(null);
    } catch (e: any) { setError(e.message); } finally { setLoading(false); }
  }, []);

  useEffect(() => {
    void load();
    const t = setInterval(() => void load(), 60000);
    return () => clearInterval(t);
  }, [load]);

  const active = pipelines?.filter((p) => p.status === 'active').length ?? 0;
  const awaiting = pipelines?.filter((p) => p.status === 'pr_open').length ?? 0;
  const completed = runs.filter((r) => r.status === 'completed');
  const failed = completed.filter((r) => r.conclusion === 'failure' || r.conclusion === 'timed_out').length;
  const success = completed.filter((r) => r.conclusion === 'success').length;

  return (
    <div className="page">
      <PageHeader
        title="Pipelines"
        description="GitHub Actions pipelines that redeploy your apps on every push, using a GitHub OIDC role in your AWS account."
        icon={GitBranch}
        actions={
          <button onClick={() => void load()} disabled={loading} className="btn btn-secondary btn-icon" title="Refresh" aria-label="Refresh">
            <RefreshCw size={16} className={loading ? 'animate-spin' : ''} />
          </button>
        }
      />

      <div className="card px-5 py-4">
        <p className="text-[11px] uppercase tracking-wider text-gray-500 mb-2">GitHub</p>
        <GitHubConnect />
      </div>

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4 lg:gap-4">
        <StatCard label="Pipelines" value={pipelines?.length ?? 0} icon={GitBranch} tone="primary" />
        <StatCard label="Active" value={active} icon={Rocket} tone="success" />
        <StatCard label="Waiting for merge" value={awaiting} icon={GitPullRequest} tone="warning" />
        <StatCard label="Recent runs passed / failed" value={`${success} / ${failed}`}
          icon={failed ? XCircle : CheckCircle2} tone={failed ? 'danger' : 'info'} />
      </div>

      {error && (
        <div className="flex items-center gap-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-600">
          <AlertTriangle size={16} /> {error}
        </div>
      )}

      {pipelines === null && !error && <div className="card"><LoadingState label="Loading pipelines…" /></div>}

      {pipelines && pipelines.length === 0 && (
        <div className="card">
          <EmptyState
            icon={GitBranch}
            title="No pipelines yet"
            description="A pipeline is generated after a deployment succeeds. Open the deployment's results to set it up."
          />
        </div>
      )}

      {pipelines && pipelines.length > 0 && (
        <div className="space-y-3">
          {pipelines.map((p) => <PipelineCard key={p.id} pipeline={p} onViewResults={onViewResults} />)}
        </div>
      )}

      {runs.length > 0 && (
        <div className="card px-5 py-4">
          <div className="flex items-center justify-between">
            <h2 className="section-title">Recent runs</h2>
            <a href="https://github.com" target="_blank" rel="noopener noreferrer" className="text-xs text-gray-400 inline-flex items-center gap-1">
              from GitHub Actions <ExternalLink size={10} />
            </a>
          </div>
          <CIRunsList runs={runs} showProject />
        </div>
      )}
    </div>
  );
}
