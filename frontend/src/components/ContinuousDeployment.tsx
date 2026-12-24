/**
 * Continuous deployment (GitHub Actions) UI.
 *
 *   ContinuousDeploymentPanel  on a successful deployment's results page: the
 *                              generated workflow, the GitHub OIDC role, the PR
 *   GitHubConnect              connect / disconnect a GitHub token
 *   CIRunsList                 workflow runs (status, commit, duration, failures)
 *   CIStatusBadge              pipeline status chip
 *
 * Nothing changes the user's AWS account or repository until they confirm in
 * the setup dialog.
 */
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import {
  AlertTriangle, CheckCircle2, ChevronDown, ChevronRight, CircleDot, Copy, Download, ExternalLink,
  GitBranch, GitPullRequest, Info, KeyRound, Loader2, RefreshCw, ShieldCheck, XCircle,
} from 'lucide-react';
import {
  connectGitHub, disconnectGitHub, downloadCIPipeline, generateCIPipeline, getDeploymentCI,
  getGitHubConnection, listCIPipelineRuns, listCIPipelines, setupCIPipeline, timeAgo,
  type CIPipeline, type CIRun, type DeploymentCI, type GitHubConnectionInfo,
} from '@/api';

const BUSY = new Set(['generating', 'setting_up']);

const STATUS: Record<string, { label: string; cls: string }> = {
  generating: { label: 'Generating', cls: 'badge-info' },
  generated:  { label: 'Ready to set up', cls: 'badge-neutral' },
  setting_up: { label: 'Setting up', cls: 'badge-info' },
  role_ready: { label: 'Role ready', cls: 'badge-info' },
  pr_open:    { label: 'PR open: merge to enable', cls: 'badge-warning' },
  active:     { label: 'Active', cls: 'badge-success' },
  failed:     { label: 'Failed', cls: 'badge-danger' },
};

export function CIStatusBadge({ status }: { status: string }) {
  const s = STATUS[status] || { label: status, cls: 'badge-neutral' };
  return <span className={`badge ${s.cls}`}>{s.label}</span>;
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds == null) return '—';
  if (seconds < 60) return `${seconds}s`;
  const m = Math.floor(seconds / 60);
  return m < 60 ? `${m}m ${seconds % 60}s` : `${Math.floor(m / 60)}h ${m % 60}m`;
}

function CopyButton({ text, label = 'Copy' }: { text: string; label?: string }) {
  const [done, setDone] = useState(false);
  return (
    <button
      type="button"
      className="btn btn-ghost btn-sm"
      onClick={() => { void navigator.clipboard.writeText(text); setDone(true); setTimeout(() => setDone(false), 1500); }}
    >
      <Copy size={13} /> {done ? 'Copied' : label}
    </button>
  );
}

function Toggle({ title, children, defaultOpen = false, right }: {
  title: ReactNode; children: ReactNode; defaultOpen?: boolean; right?: ReactNode;
}) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <div className="rounded-lg border border-gray-200">
      <div className="flex items-center justify-between gap-2 px-3 py-2">
        <button type="button" onClick={() => setOpen(!open)}
          className="flex items-center gap-1.5 text-xs font-medium text-gray-700 cursor-pointer">
          {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}{title}
        </button>
        {open && right}
      </div>
      {open && <div className="border-t border-gray-100 px-3 py-3">{children}</div>}
    </div>
  );
}

// ── GitHub connection ─────────────────────────────────────────────────────────

const TOKEN_URL = 'https://github.com/settings/personal-access-tokens/new';

export function GitHubConnect({ onChange, compact = false }: {
  onChange?: (info: GitHubConnectionInfo) => void; compact?: boolean;
}) {
  const [info, setInfo] = useState<GitHubConnectionInfo | null>(null);
  const [token, setToken] = useState('');
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => { getGitHubConnection().then(setInfo).catch(() => setInfo({ connected: false })); }, []);

  const update = (next: GitHubConnectionInfo) => { setInfo(next); onChange?.(next); };

  const save = async () => {
    setBusy(true); setError(null);
    try {
      update(await connectGitHub(token.trim()));
      setToken(''); setEditing(false);
    } catch (e: any) { setError(e.message); } finally { setBusy(false); }
  };

  if (!info) return <span className="text-xs text-gray-400">Checking GitHub…</span>;

  if (info.connected && !editing) {
    return (
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <span className="inline-flex items-center gap-1.5 text-gray-700">
          <GitBranch size={14} /> Connected as <b>{info.login}</b>
          <span className="text-gray-400">(token …{info.token_hint})</span>
        </span>
        <button className="btn btn-ghost btn-sm" onClick={() => setEditing(true)}>Replace token</button>
        <button className="btn btn-ghost btn-sm" disabled={busy}
          onClick={async () => { setBusy(true); try { update(await disconnectGitHub()); } finally { setBusy(false); } }}>
          Disconnect
        </button>
      </div>
    );
  }

  if (compact && !editing) {
    return (
      <button className="btn btn-secondary btn-sm" onClick={() => setEditing(true)}>
        <GitBranch size={14} /> Connect GitHub
      </button>
    );
  }

  return (
    <div className="space-y-2">
      <p className="text-xs text-gray-600 leading-relaxed">
        Create a{' '}
        <a href={TOKEN_URL} target="_blank" rel="noopener noreferrer" className="text-primary hover:underline">
          fine-grained personal access token
        </a>{' '}
        for the repository with <b>Contents</b>, <b>Pull requests</b> and <b>Workflows</b> set to read and write,
        and <b>Actions</b> read. (A classic token needs the <code>repo</code> and <code>workflow</code> scopes.)
        Infra Genie stores it encrypted and only uses it to open the pull request and read workflow runs.
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <input
          type="password" className="input flex-1 min-w-[220px]" placeholder="github_pat_…"
          value={token} onChange={(e) => setToken(e.target.value)} autoComplete="off"
        />
        <button className="btn btn-primary btn-sm" disabled={busy || token.trim().length < 20} onClick={() => void save()}>
          {busy ? <Loader2 size={14} className="animate-spin" /> : <KeyRound size={14} />} Connect
        </button>
        {(info.connected || compact) && (
          <button className="btn btn-ghost btn-sm" onClick={() => { setEditing(false); setError(null); }}>Cancel</button>
        )}
      </div>
      {error && <p className="text-xs text-red-600">{error}</p>}
    </div>
  );
}

// ── Runs ──────────────────────────────────────────────────────────────────────

function RunIcon({ run }: { run: CIRun }) {
  if (run.status !== 'completed') return <Loader2 size={15} className="animate-spin text-amber-500" />;
  if (run.conclusion === 'success') return <CheckCircle2 size={15} className="text-emerald-600" />;
  if (run.conclusion === 'skipped' || run.conclusion === 'cancelled' || run.conclusion === 'neutral') {
    return <CircleDot size={15} className="text-gray-400" />;
  }
  return <XCircle size={15} className="text-red-500" />;
}

export function CIRunsList({ runs, showProject = false, empty }: {
  runs: CIRun[]; showProject?: boolean; empty?: ReactNode;
}) {
  if (!runs.length) {
    return <p className="text-xs text-gray-500 py-3">{empty ?? 'No runs yet.'}</p>;
  }
  return (
    <ul className="divide-y divide-gray-100">
      {runs.map((run) => (
        <li key={`${run.pipeline_id || ''}-${run.id}`} className="py-2.5">
          <div className="flex items-start gap-3">
            <div className="pt-0.5"><RunIcon run={run} /></div>
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
                <a href={run.url} target="_blank" rel="noopener noreferrer"
                  className="truncate text-sm font-medium text-gray-800 hover:text-primary hover:underline">
                  {run.commit_message || `Run #${run.run_number}`}
                </a>
                {showProject && run.project_name && <span className="badge badge-neutral">{run.project_name}</span>}
              </div>
              <p className="mt-0.5 text-[11px] text-gray-500">
                #{run.run_number} · <span className="font-mono">{run.sha?.slice(0, 7)}</span>
                {run.author ? ` · ${run.author}` : ''} · {run.branch} · {run.event}
                {run.started_at ? ` · ${timeAgo(run.started_at)}` : ''}
                {run.status === 'completed' ? ` · ${formatDuration(run.duration_seconds)}` : ` · ${run.status}`}
              </p>
              {run.failed_jobs?.map((job) => (
                <a key={job.url} href={job.url} target="_blank" rel="noopener noreferrer"
                  className="mt-1 flex items-center gap-1 text-[11px] text-red-600 hover:underline">
                  <XCircle size={11} /> {job.job}{job.step ? ` failed at “${job.step}”` : ' failed'} <ExternalLink size={10} />
                </a>
              ))}
            </div>
            <a href={run.url} target="_blank" rel="noopener noreferrer" className="btn btn-ghost btn-icon btn-sm" title="Open on GitHub">
              <ExternalLink size={13} />
            </a>
          </div>
        </li>
      ))}
    </ul>
  );
}

export function usePipelineRuns(pipeline: CIPipeline | null) {
  const [runs, setRuns] = useState<CIRun[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const enabled = Boolean(pipeline && pipeline.pr && (pipeline.pr.state === 'open' || pipeline.pr.state === 'merged'));
  const id = pipeline?.id;
  const load = useCallback(async () => {
    if (!id) return;
    setLoading(true);
    try {
      const res = await listCIPipelineRuns(id);
      setRuns(res.runs); setError(res.error);
    } catch (e: any) { setError(e.message); } finally { setLoading(false); }
  }, [id]);
  useEffect(() => {
    if (!enabled) return;
    void load();
    const t = setInterval(() => void load(), 30000);
    return () => clearInterval(t);
  }, [enabled, load]);
  return { runs, error, loading, reload: load, enabled };
}

// ── Setup dialog ──────────────────────────────────────────────────────────────

function SetupDialog({ pipeline, github, onClose, onDone }: {
  pipeline: CIPipeline; github: GitHubConnectionInfo; onClose: () => void; onDone: () => void;
}) {
  const roleNeeded = pipeline.role.status !== 'ready' || pipeline.role.stale;
  const [createRole, setCreateRole] = useState(roleNeeded);
  const [openPr, setOpenPr] = useState(github.connected);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async () => {
    setBusy(true); setError(null);
    try {
      await setupCIPipeline(pipeline.id, { create_role: createRole, open_pr: openPr });
      onDone();
    } catch (e: any) { setError(e.message); setBusy(false); }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" role="dialog" aria-modal="true">
      <div className="card w-full max-w-lg max-h-[90vh] overflow-y-auto px-5 py-5 space-y-4">
        <div>
          <h3 className="section-title">Set up continuous deployment</h3>
          <p className="text-xs text-gray-500 mt-1">Infra Genie will do the following. Nothing else is changed.</p>
        </div>

        <label className={`flex gap-3 rounded-lg border p-3 ${createRole ? 'border-primary-200 bg-primary-50/40' : 'border-gray-200'}`}>
          <input type="checkbox" className="mt-1" checked={createRole} disabled={roleNeeded}
            onChange={(e) => setCreateRole(e.target.checked)} />
          <div className="text-xs text-gray-700 space-y-1.5">
            <p className="font-medium text-gray-800">
              {roleNeeded ? 'Create' : 'Re-apply'} the IAM role <code>{pipeline.role.name}</code> in your AWS account
            </p>
            <p>
              Trusted only by GitHub Actions in <b>{pipeline.repo}</b> on branch <b>{pipeline.branch}</b> (GitHub OIDC,
              no AWS keys stored in GitHub). It can only:
            </p>
            <ul className="list-disc pl-4 space-y-0.5">
              {pipeline.role.permissions.map((p) => <li key={p}>{p}</li>)}
            </ul>
            <p className="text-gray-500">Applied with Terraform. Adds GitHub&apos;s OIDC identity provider if the account does not have it yet.</p>
          </div>
        </label>

        <label className={`flex gap-3 rounded-lg border p-3 ${openPr ? 'border-primary-200 bg-primary-50/40' : 'border-gray-200'}`}>
          <input type="checkbox" className="mt-1" checked={openPr} disabled={!github.connected}
            onChange={(e) => setOpenPr(e.target.checked)} />
          <div className="text-xs text-gray-700 space-y-1">
            <p className="font-medium text-gray-800">Open a pull request in {pipeline.repo}</p>
            <p>
              Adds <code>{pipeline.workflow_path}</code>
              {Object.keys(pipeline.extra_files).map((f) => <span key={f}> and <code>{f}</code></span>)} on a new branch.
              Deploys start only after you merge it.
            </p>
            {!github.connected && <p className="text-amber-700">Connect GitHub first, or download the workflow instead.</p>}
          </div>
        </label>

        {error && <p className="text-xs text-red-600">{error}</p>}
        <div className="flex justify-end gap-2">
          <button className="btn btn-ghost btn-sm" onClick={onClose} disabled={busy}>Cancel</button>
          <button className="btn btn-primary btn-sm" disabled={busy || !(createRole || openPr)} onClick={() => void submit()}>
            {busy ? <Loader2 size={14} className="animate-spin" /> : <ShieldCheck size={14} />} Confirm
          </button>
        </div>
      </div>
    </div>
  );
}

// ── Main panel ────────────────────────────────────────────────────────────────

export default function ContinuousDeploymentPanel({ deploymentId }: { deploymentId: string }) {
  const [data, setData] = useState<DeploymentCI | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [repo, setRepo] = useState('');
  const [branch, setBranch] = useState('');
  const [saving, setSaving] = useState(false);
  const [dialog, setDialog] = useState(false);
  const [github, setGithub] = useState<GitHubConnectionInfo>({ connected: false });
  const waitedRef = useRef(0);
  const autoQueuedRef = useRef(false);

  const load = useCallback(async () => {
    try {
      let next = await getDeploymentCI(deploymentId);
      if (next.needs_generation && !autoQueuedRef.current) {
        autoQueuedRef.current = true;  // deployed before CI/CD existed: generate once
        await generateCIPipeline(deploymentId).catch(() => undefined);
        next = await getDeploymentCI(deploymentId);
      }
      setData(next);
      setGithub((g) => (g.connected === next.github.connected ? g : { connected: next.github.connected, login: next.github.login ?? undefined }));
      setError(null);
      return next;
    } catch (e: any) { setError(e.message); return null; }
  }, [deploymentId]);

  useEffect(() => { void load(); }, [load]);

  const pipeline = data?.pipeline ?? null;
  const busy = !pipeline || BUSY.has(pipeline.status);

  // Poll while the job runs (and briefly while the first generation is queued).
  useEffect(() => {
    if (!data?.eligible || !busy) return;
    const t = setInterval(() => { waitedRef.current += 1; void load(); }, 4000);
    return () => clearInterval(t);
  }, [data?.eligible, busy, load]);

  useEffect(() => {
    if (pipeline) { setRepo(pipeline.repo || ''); setBranch(pipeline.branch || ''); }
    else if (data?.suggested_repo) setRepo(data.suggested_repo);
  }, [pipeline?.repo, pipeline?.branch, data?.suggested_repo]); // eslint-disable-line react-hooks/exhaustive-deps

  const { runs, error: runsError, reload: reloadRuns, enabled: runsEnabled } = usePipelineRuns(pipeline);

  if (!data) return error ? <div className="card px-5 py-4 text-xs text-red-600">{error}</div> : null;
  if (!data.eligible) return null;

  const regenerate = async (body: { repo?: string; branch?: string } = {}) => {
    setSaving(true); setError(null);
    try { await generateCIPipeline(deploymentId, body); await load(); }
    catch (e: any) { setError(e.message); } finally { setSaving(false); }
  };

  const header = (
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div>
        <h2 className="section-title flex items-center gap-2"><GitBranch size={16} /> Continuous deployment</h2>
        <p className="text-xs text-gray-500 mt-0.5">
          Every push to your branch rebuilds and redeploys this app with GitHub Actions, the same way Infra Genie just did.
        </p>
      </div>
      {pipeline && <CIStatusBadge status={pipeline.status} />}
    </div>
  );

  if (!pipeline) {
    return (
      <div className="card px-5 py-5 space-y-3">
        {header}
        <div className="flex items-center gap-2 text-sm text-gray-600">
          <Loader2 size={15} className="animate-spin text-primary" /> Preparing the workflow from this deployment…
        </div>
        {waitedRef.current > 8 && (
          <button className="btn btn-secondary btn-sm" disabled={saving} onClick={() => void regenerate()}>
            <RefreshCw size={14} /> Generate now
          </button>
        )}
        {error && <p className="text-xs text-red-600">{error}</p>}
      </div>
    );
  }

  const roleReady = pipeline.role.status === 'ready' && !pipeline.role.stale;
  const repoChanged = (repo.trim() && repo.trim() !== (pipeline.repo || '')) || (branch.trim() && branch.trim() !== (pipeline.branch || ''));
  const isUpload = pipeline.source_type !== 'github';
  const lastEvent = pipeline.events[pipeline.events.length - 1];

  return (
    <div className="card px-5 py-5 space-y-4">
      {header}

      {BUSY.has(pipeline.status) && (
        <div className="flex items-center gap-2 rounded-lg bg-blue-50 border border-blue-200 px-3 py-2 text-xs text-blue-800">
          <Loader2 size={14} className="animate-spin" /> {lastEvent?.message || 'Working…'}
        </div>
      )}
      {pipeline.error && !BUSY.has(pipeline.status) && (
        <div className="flex items-start gap-2 rounded-lg bg-red-50 border border-red-200 px-3 py-2 text-xs text-red-700">
          <AlertTriangle size={14} className="mt-0.5 shrink-0" />
          <pre className="whitespace-pre-wrap font-sans">{pipeline.error}</pre>
        </div>
      )}
      {error && <p className="text-xs text-red-600">{error}</p>}

      {/* 1. Repository */}
      <section className="space-y-2">
        <p className="text-[11px] uppercase tracking-wider text-gray-500">1 · Repository</p>
        <div className="flex flex-wrap items-end gap-2">
          <label className="flex-1 min-w-[200px] text-xs text-gray-600">
            GitHub repository
            <input className="input mt-1" placeholder="owner/name" value={repo} onChange={(e) => setRepo(e.target.value)} />
          </label>
          <label className="w-44 text-xs text-gray-600">
            Deploy branch
            <input className="input mt-1" placeholder="main" value={branch} onChange={(e) => setBranch(e.target.value)} />
          </label>
          <button className="btn btn-secondary btn-sm" disabled={saving || BUSY.has(pipeline.status) || !repoChanged}
            onClick={() => void regenerate({ repo: repo.trim() || undefined, branch: branch.trim() || undefined })}>
            {saving ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />} Update
          </button>
        </div>
        {isUpload && !pipeline.repo && (
          <p className="text-xs text-amber-700">
            This project was uploaded. Enter the GitHub repository that holds its code: the AWS role trusts only that repository.
          </p>
        )}
        {pipeline.chained_to && (
          <p className="text-xs text-gray-600 flex items-center gap-1.5">
            <Info size={12} /> Deploys run after your existing “{pipeline.chained_to}” workflow passes.
          </p>
        )}
      </section>

      {/* 2. What it does */}
      <section className="space-y-2">
        <p className="text-[11px] uppercase tracking-wider text-gray-500">2 · What every push does</p>
        <ul className="space-y-1.5">
          {pipeline.tests.length > 0 && !pipeline.chained_to && (
            <li className="text-xs text-gray-700">
              <CheckCircle2 size={12} className="inline text-emerald-600 mr-1" />
              Run tests: {pipeline.tests.map((t) => `${t.command} (${t.dir})`).join(', ')}
            </li>
          )}
          {pipeline.targets.map((t) => (
            <li key={`${t.component}-${t.kind}`} className="text-xs text-gray-700">
              {t.deployable
                ? <CheckCircle2 size={12} className="inline text-emerald-600 mr-1" />
                : <AlertTriangle size={12} className="inline text-amber-600 mr-1" />}
              <b>{t.component}</b> <span className="text-gray-500">({t.kind}{t.llm && t.deployable ? ', steps by the LLM' : ''})</span>
              {Object.keys(t.details).length > 0 && (
                <span className="text-gray-500">
                  {' — '}{Object.entries(t.details).filter(([, v]) => v).map(([k, v]) => `${k}: ${v}`).join(' · ')}
                </span>
              )}
              {!t.deployable && t.error && <span className="text-amber-700"> — {t.error}</span>}
            </li>
          ))}
        </ul>
      </section>

      {/* 3. AWS access */}
      <section className="space-y-2">
        <p className="text-[11px] uppercase tracking-wider text-gray-500">3 · AWS access (GitHub OIDC)</p>
        <p className="text-xs text-gray-700">
          {roleReady ? (
            <><CheckCircle2 size={12} className="inline text-emerald-600 mr-1" />Role <code>{pipeline.role.arn}</code> trusts <code>{pipeline.role.subject}</code>.</>
          ) : pipeline.role.stale ? (
            <><AlertTriangle size={12} className="inline text-amber-600 mr-1" />The role trusts <code>{pipeline.role.subject}</code>; set it up again for {pipeline.repo} on {pipeline.branch}.</>
          ) : (
            <>No AWS keys go to GitHub. Setup creates an IAM role that only GitHub Actions in this repository and branch can assume.</>
          )}
        </p>
        {pipeline.role.ssm?.map((s) => s.message && (
          <p key={s.instance_id} className="text-xs text-amber-700"><AlertTriangle size={12} className="inline mr-1" />{s.message}</p>
        ))}
        {pipeline.role.terraform && (
          <Toggle title="Role Terraform" right={<CopyButton text={pipeline.role.terraform} />}>
            <pre className="max-h-80 overflow-auto rounded-lg bg-gray-50 p-3 text-[11px] leading-relaxed text-gray-700">{pipeline.role.terraform}</pre>
          </Toggle>
        )}
      </section>

      {/* 4. Delivery */}
      <section className="space-y-2">
        <p className="text-[11px] uppercase tracking-wider text-gray-500">4 · Add it to the repository</p>
        {pipeline.pr ? (
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <GitPullRequest size={14} className={pipeline.pr.state === 'merged' ? 'text-purple-600' : 'text-emerald-600'} />
            <a href={pipeline.pr.url} target="_blank" rel="noopener noreferrer" className="text-primary hover:underline">
              Pull request #{pipeline.pr.number}
            </a>
            <span className="text-gray-500">
              {pipeline.pr.state === 'merged' ? 'merged: pushes now deploy automatically'
                : pipeline.pr.state === 'open' ? 'open: merge it to turn on deploys'
                : 'closed without merging'}
            </span>
          </div>
        ) : (
          <GitHubConnect compact onChange={setGithub} />
        )}
      </section>

      {pipeline.warnings.length > 0 && (
        <ul className="space-y-1">
          {pipeline.warnings.map((w, i) => (
            <li key={i} className={`flex items-start gap-1.5 text-xs ${w.level === 'warning' ? 'text-amber-700' : 'text-gray-600'}`}>
              {w.level === 'warning' ? <AlertTriangle size={12} className="mt-0.5 shrink-0" /> : <Info size={12} className="mt-0.5 shrink-0" />}
              {w.message}
            </li>
          ))}
        </ul>
      )}

      {pipeline.workflow_yaml && (
        <Toggle title={<>Workflow <code className="font-normal">{pipeline.workflow_path}</code></>}
          right={<CopyButton text={pipeline.workflow_yaml} />}>
          <pre className="max-h-[480px] overflow-auto rounded-lg bg-gray-50 p-3 text-[11px] leading-relaxed text-gray-700">{pipeline.workflow_yaml}</pre>
        </Toggle>
      )}

      {/* Actions */}
      {!BUSY.has(pipeline.status) && pipeline.workflow_yaml && (
        <div className="flex flex-wrap items-center gap-2 border-t border-gray-100 pt-4">
          {(!roleReady || (!pipeline.pr || pipeline.pr.state === 'closed')) && (
            <button className="btn btn-primary btn-sm" disabled={!pipeline.repo || !pipeline.branch}
              onClick={() => setDialog(true)}>
              <ShieldCheck size={14} />
              {!roleReady ? 'Set up CI/CD' : 'Open pull request'}
            </button>
          )}
          <button className="btn btn-secondary btn-sm"
            onClick={() => void downloadCIPipeline(pipeline.id, `${(pipeline.project_name || 'app').toLowerCase().replace(/[^a-z0-9]+/g, '-')}-cicd.zip`).catch((e) => setError(e.message))}>
            <Download size={14} /> Download workflow
          </button>
          <button className="btn btn-ghost btn-sm" disabled={saving} onClick={() => void regenerate()}>
            <RefreshCw size={14} /> Regenerate
          </button>
          {!pipeline.repo && <span className="text-xs text-gray-500">Set the repository to continue.</span>}
        </div>
      )}

      {runsEnabled && (
        <section className="space-y-1">
          <div className="flex items-center justify-between">
            <p className="text-[11px] uppercase tracking-wider text-gray-500">Recent runs</p>
            <button className="btn btn-ghost btn-icon btn-sm" title="Refresh runs" onClick={() => void reloadRuns()}>
              <RefreshCw size={13} />
            </button>
          </div>
          {runsError && <p className="text-xs text-amber-700">{runsError}</p>}
          <CIRunsList runs={runs} empty={pipeline.pr?.state === 'merged'
            ? 'No runs yet. Push to the branch or start it from the Actions tab.'
            : 'Runs appear after the pull request is merged.'} />
        </section>
      )}

      {pipeline.events.length > 0 && (
        <Toggle title={`Activity (${pipeline.events.length})`}>
          <ol className="space-y-1.5">
            {[...pipeline.events].reverse().map((e, i) => (
              <li key={i} className="text-xs text-gray-600">
                <span className="text-gray-400">{timeAgo(e.at)} · </span>
                <span className={e.kind === 'error' ? 'text-red-600' : ''}>{e.message}</span>
                {e.url && <a href={e.url} target="_blank" rel="noopener noreferrer" className="ml-1 text-primary hover:underline">open</a>}
              </li>
            ))}
          </ol>
        </Toggle>
      )}

      {dialog && (
        <SetupDialog pipeline={pipeline} github={github} onClose={() => setDialog(false)}
          onDone={() => { setDialog(false); void load(); }} />
      )}
    </div>
  );
}

// ── Project summary (Projects page "CI/CD" tab) ───────────────────────────────

export function ProjectCIPipelines({ projectId }: { projectId: string }) {
  const [pipelines, setPipelines] = useState<CIPipeline[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    listCIPipelines(projectId).then(setPipelines).catch((e) => setError(e.message));
  }, [projectId]);

  if (error) return <p className="text-xs text-red-600">{error}</p>;
  if (!pipelines) return <p className="text-xs text-gray-400 py-6 text-center">Loading…</p>;
  if (!pipelines.length) {
    return (
      <div className="py-8 text-center space-y-2">
        <GitBranch size={22} className="mx-auto text-primary" />
        <p className="text-sm font-medium text-gray-700">CI/CD is set up after the first successful deployment</p>
        <p className="text-xs text-gray-500 max-w-sm mx-auto">
          Infra Genie then builds a GitHub Actions workflow from what it actually deployed (real image, bucket,
          service names), a GitHub OIDC role in your AWS account, and a pull request for your repository.
        </p>
      </div>
    );
  }
  return (
    <div className="space-y-3">
      {pipelines.map((p) => (
        <div key={p.id} className="rounded-lg border border-gray-200 px-4 py-3 space-y-1.5">
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs text-gray-600">
              {p.repo || 'No repository'}{p.branch ? ` · ${p.branch}` : ''} · deployment {p.deployment_id.slice(0, 8)}
            </span>
            <CIStatusBadge status={p.status} />
          </div>
          {p.pr && (
            <a href={p.pr.url} target="_blank" rel="noopener noreferrer" className="text-xs text-primary hover:underline inline-flex items-center gap-1">
              <GitPullRequest size={12} /> Pull request #{p.pr.number} ({p.pr.state})
            </a>
          )}
          <p className="text-xs text-gray-500">
            Deploys {p.targets.filter((t) => t.deployable).map((t) => `${t.component} (${t.kind})`).join(', ') || 'nothing yet'}.
            Manage it from the Pipelines page or the deployment&apos;s results.
          </p>
          {p.workflow_yaml && (
            <Toggle title={<code className="font-normal">{p.workflow_path}</code>} right={<CopyButton text={p.workflow_yaml} />}>
              <pre className="max-h-[360px] overflow-auto rounded-lg bg-gray-50 p-3 text-[11px] text-gray-700">{p.workflow_yaml}</pre>
            </Toggle>
          )}
        </div>
      ))}
    </div>
  );
}
