import { useState, useEffect, useCallback, useRef } from 'react';
import {
  FolderGit2, Clock, MoreVertical, Plus, Server, Search,
  CheckCircle2, AlertTriangle, Loader, X, RefreshCw, ChevronRight,
  Code, Box, Cloud, GitBranch, Shield, Activity, DollarSign,
  Cpu, Database, Layers, FileCode, ExternalLink, Terminal,
  Sparkles, Users,
  type LucideIcon,
} from 'lucide-react';
import {
  listProjects, createProject, deleteProject, analyzeProject, getProject,
  streamProjectLogs, getProjectLogs,
  uploadProjectFile, timeAgo, parseDate, ForbiddenError,
  type Project, type DeploymentPlan, type LogEntry, type ArchitectureGraph, type InfraProfile,
} from '@/api';
import { PageHeader, EmptyState, LoadingState, ErrorBanner } from '@/components/ui';
import ArchitectureDiagram from '@/components/ArchitectureDiagram';
import { ProjectCIPipelines } from '@/components/ContinuousDeployment';
import { validateZipContents } from '@/zipValidation';

// ── Infrastructure profile ──────────────────────────────────────────────────
// Chosen before artifact generation; every AI agent and the Terraform it
// produces follow it.
const INFRA_PROFILES: { value: InfraProfile; title: string; icon: LucideIcon; blurb: string; detail: string }[] = [
  {
    value: 'basic',
    title: 'Basic deployment',
    icon: Box,
    blurb: 'Fewest AWS services, lowest cost',
    detail: 'Default VPC, one container or server, single-AZ database only if needed.',
  },
  {
    value: 'scalable',
    title: 'Scalable infrastructure',
    icon: Layers,
    blurb: 'Production-grade, highly available',
    detail: 'Private VPC across 2 AZs, NAT, autoscaling (2–10 tasks), Multi-AZ data, backups, alarms, CloudFront.',
  },
];

function InfraProfilePicker({ value, onChange }: { value: InfraProfile; onChange: (v: InfraProfile) => void }) {
  return (
    <div role="radiogroup" aria-label="Infrastructure profile" className="grid grid-cols-1 sm:grid-cols-2 gap-2">
      {INFRA_PROFILES.map((p) => {
        const selected = value === p.value;
        const Icon = p.icon;
        return (
          <button
            key={p.value}
            type="button"
            role="radio"
            aria-checked={selected}
            onClick={() => onChange(p.value)}
            className={`text-left rounded-lg border px-3 py-2.5 transition-colors cursor-pointer ${
              selected ? 'border-primary bg-primary-50 ring-1 ring-primary' : 'border-gray-200 bg-gray-50 hover:border-gray-300'
            }`}
          >
            <span className="flex items-center gap-1.5 text-sm font-medium text-gray-800">
              <Icon size={14} className={selected ? 'text-primary' : 'text-gray-500'} />
              {p.title}
            </span>
            <span className="block text-[11px] font-medium text-gray-600 mt-0.5">{p.blurb}</span>
            <span className="block text-[11px] text-gray-500 mt-1 leading-snug">{p.detail}</span>
          </button>
        );
      })}
    </div>
  );
}

function infraProfileLabel(profile?: string) {
  return profile === 'scalable' ? 'Scalable infra' : 'Basic deployment';
}

// ── Upload constraints ──────────────────────────────────────────────────────
const MAX_UPLOAD_MB = 150;
const MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024;

function validateZipFile(file: File): string | null {
  const isZipExt = file.name.toLowerCase().endsWith('.zip');
  if (!isZipExt) {
    return 'Only .zip files are supported.';
  }
  if (file.size > MAX_UPLOAD_BYTES) {
    return `File exceeds the ${MAX_UPLOAD_MB}MB limit.`;
  }
  return null;
}

// ── Status config ─────────────────────────────────────────────────────────────

const statusConfig: Record<string, { dot: string; text: string; bg: string; label: string }> = {
  pending:   { dot: 'bg-gray-400',                      text: 'text-gray-500',    bg: 'bg-gray-100',   label: 'Pending' },
  analyzing: { dot: 'bg-accent animate-pulse',       text: 'text-accent-700',  bg: 'bg-accent-50',  label: 'Analyzing' },
  ready:     { dot: 'bg-emerald-500',                   text: 'text-emerald-600', bg: 'bg-emerald-50', label: 'Ready' },
  deploying: { dot: 'bg-gray-400',                      text: 'text-gray-500',    bg: 'bg-gray-100',   label: 'Approved' },
  deployed:  { dot: 'bg-gray-400',                      text: 'text-gray-500',    bg: 'bg-gray-100',   label: 'Approved' },
  failed:    { dot: 'bg-red-500',                       text: 'text-red-600',     bg: 'bg-red-50',     label: 'Failed' },
};

const sourceTypeLabels: Record<string, string> = { upload: 'File Upload', github: 'GitHub' };

// ── Artifact tabs ─────────────────────────────────────────────────────────────

const TABS: { key: keyof DeploymentPlan; label: string; icon: LucideIcon }[] = [
  { key: 'analysis',      label: 'Analysis',      icon: Cpu },
  { key: 'discovered_apps', label: 'Services',    icon: Layers },
  { key: 'docker',        label: 'Dockerfile',    icon: Box },
  { key: 'terraform',     label: 'Terraform',     icon: Cloud },
  { key: 'kubernetes',    label: 'Kubernetes',    icon: Server },
  { key: 'cicd',          label: 'CI/CD',         icon: GitBranch },
  { key: 'architecture',  label: 'Architecture',  icon: Database },
  { key: 'monitoring',    label: 'Monitoring',    icon: Activity },
  { key: 'security',      label: 'Security',      icon: Shield },
  { key: 'cost_estimate', label: 'Cost',          icon: DollarSign },
];

// ── Log level styles ──────────────────────────────────────────────────────────

const LOG_COLORS: Record<string, string> = {
  system:  'text-[#60a5fa]',   // blue
  info:    'text-gray-300',
  success: 'text-emerald-400',
  error:   'text-red-400',
  llm:     'text-accent-700',   // streamed LLM tokens - copper "thoughts"
};

// ── Live Terminal ─────────────────────────────────────────────────────────────

function AnalysisTerminal({ project, onDone }: { project: Project; onDone: () => void }) {
  const [logs, setLogs] = useState<LogEntry[]>([]);
  const [streaming, setStreaming] = useState(true);
  const [stalled, setStalled] = useState(false);
  const bottomRef = useRef<HTMLDivElement>(null);
  const cleanupRef = useRef<(() => void) | null>(null);
  const stallTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // If no log line has arrived within STALL_MS of opening the stream, the
  // backend worker probably isn't running or the LLM never responded to the
  // very first call — let the user know instead of spinning forever.
  const STALL_MS = 20000;

  useEffect(() => {
    let cancelled = false;

    stallTimerRef.current = setTimeout(() => {
      if (!cancelled) setStalled(true);
    }, STALL_MS);

    // Seed with any already-persisted logs first
    getProjectLogs(project.id)
      .then((existing) => {
        if (!cancelled && existing.length > 0) {
          setLogs(existing);
          setStalled(false);
          if (stallTimerRef.current) clearTimeout(stallTimerRef.current);
        }
      })
      .catch(() => {});

    // Open SSE stream
    const cleanup = streamProjectLogs({
      projectId: project.id,
      onLog: (entry) => {
        if (cancelled) return;
        setStalled(false);
        if (stallTimerRef.current) clearTimeout(stallTimerRef.current);
        setLogs((prev) => [...prev, entry]);
      },
      onDone: () => {
        if (!cancelled) {
          setStreaming(false);
          onDone();
        }
      },
      onError: () => {
        if (!cancelled) setStreaming(false);
      },
    });
    cleanupRef.current = cleanup;

    return () => {
      cancelled = true;
      if (stallTimerRef.current) clearTimeout(stallTimerRef.current);
      cleanup();
    };
  }, [project.id]); // eslint-disable-line react-hooks/exhaustive-deps

  // Auto-scroll to bottom
  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [logs]);

  const formatTs = (ts: string) => {
    try { return parseDate(ts).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }); }
    catch { return ts; }
  };

  // Last non-terminal log line — shown as a pinned "currently doing this" readout
  // so the user always sees what the LLM is working on right now, without
  // having to watch the scrolling terminal.
  const current = logs.length > 0 ? logs[logs.length - 1] : null;

  return (
    <div className="flex flex-col h-full">
      {/* Terminal header bar */}
      <div className="flex items-center gap-2 px-4 py-2 bg-[#1a1a2e] rounded-t-xl border-b border-[#2a2a4a]">
        <Terminal size={13} className="text-[#60a5fa]" />
        <span className="text-[#60a5fa] text-xs font-mono font-semibold">Analysis Pipeline</span>
        <div className="ml-auto flex items-center gap-2">
          {streaming ? (
            <>
              <span className="w-2 h-2 rounded-full bg-emerald-400 animate-pulse" />
              <span className="text-emerald-400 text-[10px] font-mono">LIVE</span>
            </>
          ) : (
            <>
              <span className="w-2 h-2 rounded-full bg-gray-500" />
              <span className="text-gray-500 text-[10px] font-mono">DONE</span>
            </>
          )}
        </div>
      </div>

      {/* Currently-working-on readout — pinned above the scrolling log */}
      {current && streaming && (
        <div className="flex items-center gap-2 px-4 py-2 bg-[#12122a] border-b border-[#2a2a4a] text-xs font-mono">
          <Loader size={11} className="animate-spin text-[#60a5fa] shrink-0" />
          <span className="text-gray-500 shrink-0">Currently:</span>
          <span className="text-accent-700 shrink-0 max-w-[140px] truncate">[{current.agent}]</span>
          <span className="text-gray-200 truncate">{current.message}</span>
        </div>
      )}

      {/* Stalled warning — no log lines arrived within STALL_MS */}
      {stalled && logs.length === 0 && streaming && (
        <div className="flex items-start gap-2 px-4 py-2 bg-[#2a1a12] border-b border-[#2a2a4a] text-xs">
          <span className="text-[#f0a860] shrink-0">⚠️</span>
          <span className="text-[#f0a860]">
            This is taking longer than expected. Make sure the backend worker (<code className="font-mono">python worker.py</code>) is running and the LLM service is reachable.
          </span>
        </div>
      )}

      {/* Log lines */}
      <div className="flex-1 overflow-y-auto bg-[#0d0d1a] rounded-b-xl p-4 font-mono text-xs space-y-1 min-h-0">
        {logs.length === 0 && (
          <div className="flex items-center gap-2 text-gray-600">
            <Loader size={11} className="animate-spin text-primary" />
            <span>Waiting for agents to start…</span>
          </div>
        )}
        {logs.map((entry, i) => {
          const kind = (entry.kind || entry.level) as string;
          const isLlm = kind === 'llm' || entry.streaming === true;
          if (isLlm) {
            // Streamed LLM tokens: render inline without timestamp/level clutter so
            // the user reads the model's reasoning as a flowing text block.
            return (
              <div key={i} className="flex gap-2 leading-snug">
                <span className="text-accent-700/70 shrink-0 select-none text-[10px]">▶</span>
                <span className="text-accent-700/90 flex-1 break-words text-[11px]">
                  {entry.message}
                </span>
              </div>
            );
          }
          return (
            <div key={i} className="flex gap-2 leading-relaxed">
              <span className="text-gray-600 shrink-0 select-none">{formatTs(entry.ts)}</span>
              <span className={`shrink-0 w-14 truncate ${LOG_COLORS[kind] ?? 'text-gray-400'} select-none`}>
                {kind.toUpperCase()}
              </span>
              <span className="text-accent-700 shrink-0 max-w-[140px] truncate">[{entry.agent}]</span>
              <span className={`flex-1 break-all ${LOG_COLORS[kind] ?? 'text-gray-300'}`}>
                {entry.message}
              </span>
            </div>
          );
        })}
        {streaming && logs.length > 0 && (
          <div className="flex items-center gap-1 text-gray-600 mt-1">
            <span className="animate-pulse">▋</span>
          </div>
        )}
        <div ref={bottomRef} />
      </div>
    </div>
  );
}

// ── Project Detail Drawer ─────────────────────────────────────────────────────

function ProjectDrawer({ project, onClose, onRefresh }: {
  project: Project;
  onClose: () => void;
  onRefresh: (p: Project) => void;
}) {
  const [activeTab, setActiveTab] = useState<keyof DeploymentPlan>('analysis');
  // Profile used for the next analysis run (defaults to the project's).
  const [nextProfile, setNextProfile] = useState<InfraProfile>(project.infra_profile || 'basic');
  const pollingRef = useRef(false);
  const plan = project.deployment_plan;
  const analysis = plan?.analysis || project.analysis_result;

  // Poll for status change while analyzing — stops as soon as status changes.
  // Keyed only on project.id so re-renders mid-poll don't restart the interval.
  useEffect(() => {
    if (project.status !== 'analyzing') return;
    if (pollingRef.current) return;
    pollingRef.current = true;

    const interval = setInterval(async () => {
      try {
        const fresh = await getProject(project.id);
        // Only update the drawer project — do NOT call load() on the parent list
        onRefresh(fresh);
        if (fresh.status !== 'analyzing') {
          clearInterval(interval);
          pollingRef.current = false;
        }
      } catch { /* ignore */ }
    }, 4000);

    return () => {
      clearInterval(interval);
      pollingRef.current = false;
    };
  }, [project.id]); // eslint-disable-line react-hooks/exhaustive-deps

  const renderTabContent = () => {
    if (!plan && project.status === 'analyzing') {
      return (
        <AnalysisTerminal
          project={project}
          onDone={async () => {
            try {
              const fresh = await getProject(project.id);
              onRefresh(fresh);
            } catch { /* ignore */ }
          }}
        />
      );
    }

    if (!plan && project.status === 'pending') {
      return (
        <div className="flex flex-col items-center justify-center py-16 text-center">
          <div className="w-14 h-14 rounded-xl bg-primary-50 flex items-center justify-center mb-4">
            <Code size={24} className="text-primary" />
          </div>
          <p className="text-gray-800 text-sm font-semibold">Not analyzed yet</p>
          <p className="text-gray-500 text-xs mt-1 mb-4">Choose the infrastructure you want, then run the AI agent pipeline.</p>
          <div className="w-full max-w-md mb-4">
            <InfraProfilePicker value={nextProfile} onChange={setNextProfile} />
          </div>
          <button
            onClick={async () => { const u = await analyzeProject(project.id, nextProfile); onRefresh(u); }}
            className="btn btn-primary btn-sm"
          >
            <CheckCircle2 size={13} /> Run Analysis
          </button>
        </div>
      );
    }

    if (!plan && project.status === 'failed') {
      const errorLogs = (project.logs || []).filter((l) => l.level === 'error');
      const lastError = errorLogs[errorLogs.length - 1];
      return (
        <div className="flex flex-col items-center justify-center py-12 text-center px-4">
          <div className="w-14 h-14 rounded-xl bg-red-50 flex items-center justify-center mb-4">
            <AlertTriangle size={24} className="text-red-500" />
          </div>
          <p className="text-gray-800 text-sm font-semibold">Analysis failed — LLM unreachable</p>
          <p className="text-gray-500 text-xs mt-1 max-w-sm">
            {lastError?.message || 'The LLM service could not be reached. Check that your backend worker is running and the model endpoint is configured correctly.'}
          </p>
          {errorLogs.length > 0 && (
            <div className="mt-4 w-full max-w-md text-left bg-[#0d0d1a] rounded-lg p-3 font-mono text-[11px] text-red-400 space-y-1 max-h-40 overflow-y-auto">
              {errorLogs.slice(-5).map((l, i) => (
                <div key={i} className="break-all">[{l.agent}] {l.message}</div>
              ))}
            </div>
          )}
          <button
            onClick={async () => { const u = await analyzeProject(project.id); onRefresh(u); }}
            className="btn btn-primary btn-sm mt-4"
          >
            <RefreshCw size={13} /> Retry Analysis
          </button>
        </div>
      );
    }

    if (!plan) return <div className="py-16 text-center text-gray-400 text-sm">No analysis data available.</div>;

    // ── Tab: Analysis ──
    if (activeTab === 'analysis') {
      // Prefer analysis.static (new shape); fall back to project.detailed_analysis for
      // old DB rows that were analysed before the schema change.
      const det = analysis?.static ?? project.detailed_analysis ?? null;
      const summary = det?.summary;
      return (
        <div className="space-y-4">
          {det && summary ? (
            <>
              {/* Project overview card */}
              <div className="bg-gradient-to-r from-primary to-primary-hover rounded-xl p-4 text-white">
                <div className="flex items-center justify-between mb-2">
                  <p className="text-xs font-semibold uppercase tracking-wider opacity-70">Project Overview</p>
                  <span className="text-[10px] px-2 py-0.5 rounded-full bg-white/15 font-semibold">
                    {det.containerization.has_dockerfile ? '🐳 Docker' : 'no Docker'}
                    {det.ci_cd.present && ' · ⚙️ CI'}
                    {det.has_database_hint && ' · 💾 DB'}
                  </span>
                </div>
                <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
                  <div><p className="text-[10px] opacity-70 uppercase">Language</p><p className="text-sm font-semibold truncate">{summary.primary_language || '—'}</p></div>
                  <div><p className="text-[10px] opacity-70 uppercase">Framework</p><p className="text-sm font-semibold truncate">{summary.primary_framework || '—'}</p></div>
                  <div><p className="text-[10px] opacity-70 uppercase">Pkg manager</p><p className="text-sm font-semibold truncate">{summary.package_manager || '—'}</p></div>
                  <div><p className="text-[10px] opacity-70 uppercase">LOC</p><p className="text-sm font-semibold">{(summary.total_loc ?? 0).toLocaleString()}</p></div>
                </div>
                <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mt-3 text-xs">
                  <div><span className="opacity-70">Files</span> <b>{summary.total_files}</b></div>
                  <div><span className="opacity-70">Source</span> <b>{summary.source_files}</b></div>
                  <div><span className="opacity-70">Tests</span> <b>{summary.test_files}</b></div>
                  <div><span className="opacity-70">Docs</span> <b>{summary.doc_files}</b></div>
                </div>
              </div>
              {/* Languages breakdown */}
              {det.languages.length > 0 && (
                <div className="bg-white border border-gray-100 rounded-xl p-4">
                  <p className="text-gray-500 text-[11px] font-semibold uppercase tracking-wider mb-2">Languages</p>
                  <div className="space-y-1.5">
                    {det.languages.slice(0, 8).map((l) => (
                      <div key={l.name} className="flex items-center gap-3 text-xs">
                        <span className="text-gray-700 w-32 truncate font-medium">{l.name}</span>
                        <div className="flex-1 h-2 rounded-full bg-gray-100 overflow-hidden">
                          <div className="h-full bg-primary" style={{ width: `${(l.loc / Math.max(summary.total_loc || 1, 1)) * 100}%` }} />
                        </div>
                        <span className="text-gray-500 w-24 text-right">{l.files} files · {l.loc.toLocaleString()} LOC</span>
                      </div>
                    ))}
                  </div>
                </div>
              )}
              {/* Tooling grid */}
              {[
                { title: 'Frameworks',       items: det.frameworks,          icon: Layers },
                { title: 'Build tools',      items: det.build_tools,         icon: Box },
                { title: 'Testing',          items: det.tests,               icon: CheckCircle2 },
                { title: 'Linters',          items: det.linters_formatters,  icon: Code },
                { title: 'Databases / ORMs', items: det.databases_orms,      icon: Database },
                { title: 'Cloud SDKs',       items: det.cloud_sdks,          icon: Cloud },
              ].filter((g) => g.items && g.items.length > 0).map((g) => {
                const Ico = g.icon;
                return (
                  <div key={g.title} className="bg-gray-50 rounded-xl p-3">
                    <p className="text-gray-500 text-[11px] uppercase font-semibold tracking-wider mb-2 flex items-center gap-1.5">
                      <Ico size={11} />{g.title}
                    </p>
                    <div className="flex flex-wrap gap-1.5">
                      {g.items.map((it, idx) => (
                        <span key={idx} className="px-2.5 py-1 rounded-full bg-white text-[11px] font-medium text-gray-700 border border-gray-200">
                          {it.name}{it.version && <span className="ml-1.5 text-gray-400 font-normal">v{it.version}</span>}
                        </span>
                      ))}
                    </div>
                  </div>
                );
              })}
              {det.entry_points.length > 0 && (
                <div className="bg-gray-50 rounded-xl p-3">
                  <p className="text-gray-500 text-[11px] uppercase font-semibold tracking-wider mb-2">Entry points</p>
                  <div className="space-y-1">
                    {det.entry_points.slice(0, 8).map((ep, i) => (
                      <p key={i} className="text-[11px] text-gray-700 font-mono">→ {ep}</p>
                    ))}
                  </div>
                </div>
              )}
              {det.environment_variables_hint.length > 0 && (
                <div className="bg-gray-50 rounded-xl p-3">
                  <p className="text-gray-500 text-[11px] uppercase font-semibold tracking-wider mb-2">Environment variable hints</p>
                  <div className="flex flex-wrap gap-1.5">
                    {det.environment_variables_hint.slice(0, 16).map((k, i) => (
                      <span key={i} className="px-2 py-0.5 rounded text-[10px] font-mono bg-white border border-gray-200 text-gray-700">{k}</span>
                    ))}
                  </div>
                </div>
              )}
              {/* AI commentary — only when notes are present */}
              {analysis?.notes && (
                <div className="bg-accent-50 border border-accent-200 rounded-xl p-3">
                  <p className="text-accent-700 text-[10px] uppercase font-semibold tracking-wider mb-1.5 flex items-center gap-1.5">
                    <Sparkles size={11} /> AI Commentary
                  </p>
                  <p className="text-gray-700 text-xs leading-relaxed">{analysis.notes}</p>
                </div>
              )}
            </>
          ) : analysis ? (
            <div className="grid grid-cols-2 gap-3">
              {[
                { label: 'Language', value: analysis.language },
                { label: 'Framework', value: analysis.framework },
                { label: 'Complexity', value: analysis.complexity },
                { label: 'Strategy', value: analysis.recommended_strategy || plan?.strategy },
                { label: 'Database', value: analysis.has_database ? 'Yes' : 'No' },
                { label: 'Frontend', value: analysis.has_frontend ? 'Yes' : 'No' },
              ].map(({ label, value }) => value && (
                <div key={label} className="bg-gray-50 rounded-xl p-3">
                  <p className="text-gray-500 text-[11px] uppercase tracking-wider mb-1">{label}</p>
                  <p className="text-gray-800 text-sm font-semibold capitalize">{String(value)}</p>
                </div>
              ))}
              {analysis.notes && (
                <div className="col-span-2 bg-primary-50 rounded-xl p-3">
                  <p className="text-gray-500 text-[11px] uppercase tracking-wider mb-1">AI Notes</p>
                  <p className="text-gray-700 text-xs leading-relaxed">{analysis.notes}</p>
                </div>
              )}
            </div>
          ) : (
            <p className="text-gray-400 text-sm text-center py-8">No analysis data.</p>
          )}
        </div>
      );
    }

    // ── Tab: Discovered Services ──
    if (activeTab === 'discovered_apps') {
      const apps = plan.discovered_apps || [];
      if (!apps.length) return <p className="text-gray-400 text-sm text-center py-8">No services discovered.</p>;
      return (
        <div className="space-y-3">
          {apps.map((app, i) => (
            <div key={i} className="bg-gray-50 rounded-xl p-4 flex items-start gap-3">
              <div className="w-9 h-9 rounded-lg bg-primary-50 flex items-center justify-center flex-shrink-0">
                <Layers size={16} className="text-primary" />
              </div>
              <div>
                <p className="text-gray-800 text-sm font-semibold">{app.name}</p>
                <div className="flex items-center gap-2 mt-1 flex-wrap">
                  <span className="text-[10px] px-2 py-0.5 rounded-full bg-primary-50 text-primary font-medium">{app.type}</span>
                  {app.tech && <span className="text-[10px] px-2 py-0.5 rounded-full bg-gray-100 text-gray-500">{app.tech}</span>}
                  {app.port && <span className="text-gray-500 text-[11px]">:{app.port}</span>}
                  {app.path && app.path !== '.' && <span className="text-gray-500 text-[11px] font-mono">{app.path}/</span>}
                </div>
              </div>
            </div>
          ))}
        </div>
      );
    }

    // ── Tab: CI/CD (generated after the first successful deployment) ──
    if (activeTab === 'cicd') {
      return <ProjectCIPipelines projectId={project.id} />;
    }

    // ── Tab: Architecture diagram ──
    if (activeTab === 'architecture') {
      const arch = plan.architecture;

      // New structured graph format
      if (arch && typeof arch === 'object' && 'nodes' in arch) {
        return <ArchitectureDiagram graph={arch as ArchitectureGraph} />;
      }

      // Legacy plain-text fallback (old projects stored a string)
      if (typeof arch === 'string' && arch.trim()) {
        return (
          <div className="relative">
            <button
              onClick={() => navigator.clipboard.writeText(arch)}
              className="absolute top-2 right-2 px-2.5 py-1 rounded-lg bg-white/80 text-gray-500 text-[10px] font-medium hover:bg-white border border-gray-200 cursor-pointer transition-colors z-10"
            >
              Copy
            </button>
            <pre className="text-[11px] text-gray-700 bg-gray-50 rounded-xl p-4 overflow-x-auto overflow-y-auto max-h-[460px] whitespace-pre-wrap leading-relaxed">
              {arch}
            </pre>
          </div>
        );
      }

      return <p className="text-gray-400 text-sm text-center py-8">No architecture data.</p>;
    }

    // ── All other tabs: code/text artifact ──
    const content = plan[activeTab];
    if (!content || (typeof content === 'object' && !Object.keys(content).length)) {
      return <p className="text-gray-400 text-sm text-center py-8">No output for this agent.</p>;
    }
    const text = typeof content === 'string' ? content : JSON.stringify(content, null, 2);
    return (
      <div className="relative">
        <button
          onClick={() => navigator.clipboard.writeText(text)}
          className="absolute top-2 right-2 px-2.5 py-1 rounded-lg bg-white/80 text-gray-500 text-[10px] font-medium hover:bg-white border border-gray-200 cursor-pointer transition-colors z-10"
        >
          Copy
        </button>
        <pre className="text-[11px] text-gray-700 bg-gray-50 rounded-xl p-4 overflow-x-auto overflow-y-auto max-h-[460px] whitespace-pre-wrap leading-relaxed">
          {text}
        </pre>
      </div>
    );
  };

  const availableTabs = TABS.filter(({ key }) => {
    if (key === 'analysis') return true;
    if (key === 'discovered_apps') return !!(plan?.discovered_apps?.length);
    if (key === 'cicd') return !!plan;
    return !!(plan?.[key]);
  });

  return (
    <div className="fixed inset-0 z-50 flex">
      {/* Backdrop */}
      <div className="flex-1 bg-black/40 backdrop-blur-sm" onClick={onClose} />

      {/* Drawer */}
      <div className="w-full max-w-2xl bg-white h-full flex flex-col shadow-2xl overflow-hidden">
        {/* Header */}
        <div className="flex items-start justify-between px-6 py-5 border-b border-gray-100 flex-shrink-0">
          <div className="flex items-center gap-3 min-w-0">
            <div className="w-10 h-10 rounded-xl bg-primary-50 flex items-center justify-center flex-shrink-0">
              <Server size={18} className="text-primary" />
            </div>
            <div className="min-w-0">
              <h2 className="text-gray-800 font-semibold text-base truncate">{project.name}</h2>
              <div className="flex items-center gap-2 mt-0.5 flex-wrap">
                {(() => {
                  const sc = statusConfig[project.status] || statusConfig.pending;
                  return (
                    <span className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-xs font-medium ${sc.bg} ${sc.text}`}>
                      <span className={`w-1.5 h-1.5 rounded-full ${sc.dot}`} />{sc.label}
                      {project.status === 'analyzing' && <Loader size={10} className="animate-spin ml-0.5" />}
                    </span>
                  );
                })()}
                <span className="text-gray-500 text-xs">{sourceTypeLabels[project.source_type] || project.source_type}</span>
                <span className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs font-medium ${
                  project.infra_profile === 'scalable' ? 'bg-primary-50 text-primary' : 'bg-gray-100 text-gray-600'
                }`}>
                  {project.infra_profile === 'scalable' ? <Layers size={10} /> : <Box size={10} />}
                  {infraProfileLabel(project.infra_profile)}
                </span>
                <span className="text-gray-500 text-xs flex items-center gap-1"><Clock size={10} />{timeAgo(project.created_at)}</span>
              </div>
            </div>
          </div>
          <button onClick={onClose} className="text-gray-400 hover:text-gray-600 cursor-pointer flex-shrink-0 ml-3">
            <X size={20} />
          </button>
        </div>

        {/* Description + github */}
        {(project.description || project.github_url) && (
          <div className="px-6 py-3 border-b border-gray-100 flex-shrink-0 bg-gray-50">
            {project.description && <p className="text-gray-600 text-xs leading-relaxed">{project.description}</p>}
            {project.github_url && (
              <a href={project.github_url} target="_blank" rel="noopener noreferrer"
                className="inline-flex items-center gap-1 text-xs text-primary hover:underline mt-1">
                <ExternalLink size={10} />{project.github_url}
              </a>
            )}
          </div>
        )}

        {/* Tabs */}
        {plan && (
          <div className="flex items-center gap-1 px-4 py-2 border-b border-gray-100 overflow-x-auto flex-shrink-0 bg-white">
            {availableTabs.map(({ key, label, icon: Icon }) => (
              <button
                key={key}
                onClick={() => setActiveTab(key)}
                className={`flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium whitespace-nowrap transition-colors cursor-pointer flex-shrink-0 ${
                  activeTab === key
                    ? 'bg-primary text-white'
                    : 'text-gray-500 hover:bg-gray-100'
                }`}
              >
                <Icon size={11} />{label}
              </button>
            ))}
          </div>
        )}

        {/* Content */}
        <div className={`flex-1 min-h-0 ${project.status === 'analyzing' && !plan ? 'overflow-hidden px-4 py-4' : 'overflow-y-auto px-6 py-5'}`}>
          {renderTabContent()}
        </div>

        {/* Footer actions */}
        <div className="px-6 py-4 border-t border-gray-100 flex items-center justify-between flex-shrink-0 bg-white">
          <button
            onClick={async () => { try { await deleteProject(project.id); onClose(); } catch (e: any) { alert(e.message); } }}
            className="px-3 py-2 rounded-lg bg-red-50 text-red-500 text-xs font-medium hover:bg-red-100 cursor-pointer transition-colors border border-red-200"
          >
            Delete Project
          </button>
          <div className="flex flex-col items-end gap-2">
            <div className="flex items-center gap-2">
              {project.status === 'pending' && (
                <button
                  onClick={async () => { const u = await analyzeProject(project.id); onRefresh(u); }}
                  className="btn btn-primary btn-sm"
                >
                  <CheckCircle2 size={13} /> Analyze
                </button>
              )}
              {(project.status === 'ready' || project.status === 'deployed') && (
                <button
                  onClick={async () => { const u = await analyzeProject(project.id); onRefresh(u); }}
                  className="flex items-center gap-1.5 px-4 py-2 rounded-lg bg-white border border-gray-200 text-gray-500 text-xs font-medium hover:bg-gray-50 cursor-pointer transition-colors"
                >
                  <RefreshCw size={13} /> Re-analyze
                </button>
              )}
            </div>
            {(project.status === 'ready' || project.status === 'deployed') && (
              <p className="text-gray-500 text-[11px]">Create and review a Terraform plan from the Deployments page.</p>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

// ── Main Page ─────────────────────────────────────────────────────────────────

interface NewProjectForm {
  name: string; description: string; source_type: string; github_url: string;
  infra_profile: InfraProfile;
}

const EMPTY_PROJECT_FORM: NewProjectForm = {
  name: '', description: '', source_type: 'upload', github_url: '', infra_profile: 'basic',
};

export default function ProjectsPage() {
  const [projects, setProjects] = useState<Project[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [search, setSearch] = useState('');
  const [filter, setFilter] = useState('all');
  const [view, setView] = useState<'grid' | 'list'>('grid');
  const [showModal, setShowModal] = useState(false);
  const [menuOpen, setMenuOpen] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [formError, setFormError] = useState('');
  const [selectedProject, setSelectedProject] = useState<Project | null>(null);
  const [form, setForm] = useState<NewProjectForm>(EMPTY_PROJECT_FORM);
  const [uploadFile, setUploadFile] = useState<File | null>(null);
  const [uploadCheckStatus, setUploadCheckStatus] = useState<'idle' | 'checking' | 'valid'>('idle');
  const [uploadDragActive, setUploadDragActive] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const uploadValidationRunRef = useRef(0);

  const clearUploadSelection = () => {
    uploadValidationRunRef.current += 1;
    setUploadFile(null);
    setUploadCheckStatus('idle');
    if (fileInputRef.current) fileInputRef.current.value = '';
  };

  const handleFilePicked = (picked: File | null | undefined) => {
    if (!picked) return;
    const err = validateZipFile(picked);
    if (err) {
      setFormError(err);
      clearUploadSelection();
      return;
    }
    const validationRun = ++uploadValidationRunRef.current;
    setUploadFile(picked);
    setUploadCheckStatus('checking');
    setFormError('');
    void validateZipContents(picked).then((result) => {
      if (validationRun !== uploadValidationRunRef.current) return;
      if (result.valid) {
        setUploadCheckStatus('valid');
        return;
      }
      setUploadFile(null);
      setUploadCheckStatus('idle');
      setFormError(result.message);
      if (fileInputRef.current) fileInputRef.current.value = '';
    });
  };

  const load = useCallback(async () => {
    try {
      setLoading(true);
      setError('');
      const data = await listProjects();
      setProjects(data);
    } catch (e: any) {
      if (e instanceof ForbiddenError) {
        setError('__no_org__');
      } else {
        setError(e.message || 'Failed to load projects');
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const filtered = projects
    .filter((p) => filter === 'all' || p.status === filter)
    .filter((p) =>
      p.name.toLowerCase().includes(search.toLowerCase()) ||
      (p.description || '').toLowerCase().includes(search.toLowerCase())
    );

  const handleCreate = async () => {
    if (!form.name.trim()) { setFormError('Project name is required.'); return; }
    if (form.source_type === 'github' && !form.github_url.trim()) {
      setFormError('GitHub URL is required.'); return;
    }
    if (form.source_type === 'upload' && uploadCheckStatus === 'checking') {
      setFormError('Checking ZIP contents…'); return;
    }
    if (form.source_type === 'upload' && !uploadFile) {
      setFormError('Please select a .zip file to upload.'); return;
    }
    try {
      setCreating(true);
      setFormError('');
      const created = await createProject({
        name: form.name.trim(),
        description: form.description.trim() || undefined,
        source_type: form.source_type,
        github_url: form.github_url.trim() || undefined,
        infra_profile: form.infra_profile,
      });
      let finalProject = created;
      if (form.source_type === 'upload' && uploadFile) {
        try {
          finalProject = await uploadProjectFile(created.id, uploadFile);
        } catch (e: any) {
          // Project record exists but the file failed to attach — surface this
          // clearly rather than silently leaving an empty project behind.
          setFormError(e.message || 'Project created, but file upload failed. You can retry from the project detail view.');
          setProjects((prev) => [created, ...prev]);
          setCreating(false);
          return;
        }
      }
      setProjects((prev) => [finalProject, ...prev]);
      setShowModal(false);
      setForm(EMPTY_PROJECT_FORM);
      clearUploadSelection();
    } catch (e: any) {
      setFormError(e.message || 'Failed to create project');
    } finally {
      setCreating(false);
    }
  };

  const handleDelete = async (id: string) => {
    try {
      await deleteProject(id);
      setProjects((prev) => prev.filter((p) => p.id !== id));
      if (selectedProject?.id === id) setSelectedProject(null);
    } catch (e: any) { alert(e.message); }
    setMenuOpen(null);
  };

  const handleRefresh = (updated: Project) => {
    // Update the project in the list in-place — no API refetch of the full list
    setProjects((prev) => prev.map((p) => (p.id === updated.id ? updated : p)));
    setSelectedProject(updated);
  };

  const openProject = async (project: Project) => {
    // Fetch fresh copy so drawer has latest analysis_result / deployment_plan
    try {
      const fresh = await getProject(project.id);
      setSelectedProject(fresh);
    } catch {
      setSelectedProject(project);
    }
  };

  return (
    <div className="page">
      <PageHeader
        title="Projects"
        description="Manage your applications and their deployment analysis."
        icon={FolderGit2}
        actions={
          <>
            <button onClick={load} disabled={loading} className="btn btn-secondary btn-icon" title="Refresh" aria-label="Refresh projects">
              <RefreshCw size={16} className={loading ? 'animate-spin' : ''} />
            </button>
            <button onClick={() => setShowModal(true)} className="btn btn-primary">
              <Plus size={16} /> New Project
            </button>
          </>
        }
      />

      {/* Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-1 rounded-lg border border-gray-200 bg-white p-1" role="tablist" aria-label="Filter by status">
          {['all', 'pending', 'analyzing', 'ready', 'deployed', 'failed'].map((f) => (
            <button key={f} onClick={() => setFilter(f)} role="tab" aria-selected={filter === f}
              className={`h-7 rounded-md px-2.5 text-[13px] font-medium capitalize transition-colors ${
                filter === f ? 'bg-primary text-white' : 'text-gray-600 hover:bg-gray-100 hover:text-gray-900'
              }`}>
              {f}
            </button>
          ))}
        </div>
        <div className="flex items-center gap-2">
          <div className="relative">
            <Search size={15} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-gray-400" />
            <input type="text" placeholder="Search projects…" value={search} aria-label="Search projects"
              onChange={(e) => setSearch(e.target.value)}
              className="input w-48 pl-9 sm:w-56" />
          </div>
          <div className="flex h-9 overflow-hidden rounded-lg border border-gray-200 bg-white p-0.5" role="group" aria-label="View">
            <button onClick={() => setView('grid')} aria-pressed={view === 'grid'} className={`rounded-md px-3 text-[13px] font-medium ${view === 'grid' ? 'bg-gray-100 text-gray-900' : 'text-gray-500 hover:text-gray-800'}`}>Grid</button>
            <button onClick={() => setView('list')} aria-pressed={view === 'list'} className={`rounded-md px-3 text-[13px] font-medium ${view === 'list' ? 'bg-gray-100 text-gray-900' : 'text-gray-500 hover:text-gray-800'}`}>List</button>
          </div>
        </div>
      </div>

      {/* Loading */}
      {loading && <div className="card"><LoadingState label="Loading projects…" /></div>}

      {/* Error */}
      {error && !loading && (
        error === '__no_org__' ? (
          <div className="card">
            <EmptyState
              icon={Users}
              title="No organization yet"
              description="You don't belong to any organization yet. Ask an org owner to invite you, or create an organization in Settings."
            />
          </div>
        ) : (
          <ErrorBanner message={error} action={<button onClick={load} className="btn btn-secondary btn-sm">Retry</button>} />
        )
      )}

      {/* Empty */}
      {!loading && !error && filtered.length === 0 && (
        <div className="card">
          <EmptyState
            icon={FolderGit2}
            title="No projects found"
            description={search || filter !== 'all' ? 'Try a different filter or search.' : 'Create your first project to get started. Upload a ZIP or link a GitHub repository and Infra Genie will analyze it.'}
            action={!search && filter === 'all' ? (
              <button onClick={() => setShowModal(true)} className="btn btn-secondary">
                <Plus size={16} /> New Project
              </button>
            ) : undefined}
          />
        </div>
      )}

      {/* Grid view */}
      {!loading && !error && filtered.length > 0 && view === 'grid' && (
        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
          {filtered.map((project) => {
            const sc = statusConfig[project.status] || statusConfig.pending;
            return (
              <div key={project.id}
                onClick={() => openProject(project)}
                className="card p-5 hover:border-gray-300 hover:shadow-sm transition-all group cursor-pointer relative flex flex-col">
                <div className="flex items-start justify-between mb-3">
                  <div className="flex items-center gap-3">
                    <div className="w-10 h-10 rounded-xl bg-primary-50 flex items-center justify-center">
                      <Server size={18} className="text-primary" />
                    </div>
                    <div>
                      <h3 className="section-title">{project.name}</h3>
                      <p className="text-gray-500 text-xs">{sourceTypeLabels[project.source_type] || project.source_type}</p>
                    </div>
                  </div>
                  <div className="relative" onClick={(e) => e.stopPropagation()}>
                    <button
                      onClick={() => setMenuOpen(menuOpen === project.id ? null : project.id)}
                      className="btn btn-ghost btn-sm btn-icon -mr-2 -mt-1"
                      aria-label={`Actions for ${project.name}`}
                      aria-expanded={menuOpen === project.id}>
                      <MoreVertical size={16} />
                    </button>
                    {menuOpen === project.id && (
                      <div className="absolute right-0 top-8 z-20 bg-white border border-gray-200 rounded-[10px] shadow-[var(--shadow-pop)] py-1 w-40">
                        <button onClick={() => { openProject(project); setMenuOpen(null); }}
                          className="w-full text-left px-3.5 py-2 text-[13px] text-gray-700 hover:bg-gray-50">View Details</button>
                        <button onClick={() => { analyzeProject(project.id).then(handleRefresh); setMenuOpen(null); }}
                          className="w-full text-left px-3.5 py-2 text-[13px] text-gray-700 hover:bg-gray-50">Analyze</button>
                        <button onClick={() => handleDelete(project.id)}
                          className="w-full text-left px-3.5 py-2 text-[13px] text-red-700 hover:bg-red-50">Delete</button>
                      </div>
                    )}
                  </div>
                </div>

                <p className="text-gray-500 text-[13px] leading-5 mb-4 line-clamp-2 flex-1">
                  {project.description || <span className="italic text-gray-400">No description</span>}
                </p>

                <div className="flex items-center gap-2 mb-4 flex-wrap">
                  <span className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-xs font-medium ${sc.bg} ${sc.text}`}>
                    <span className={`w-1.5 h-1.5 rounded-full ${sc.dot}`} />{sc.label}
                    {project.status === 'analyzing' && <Loader size={10} className="animate-spin ml-0.5" />}
                  </span>
                  {project.deployment_plan?.analysis?.language && (
                    <span className="text-gray-500 text-xs px-2 py-0.5 rounded bg-gray-100">
                      {project.deployment_plan.analysis.language}
                    </span>
                  )}
                </div>

                <div className="flex items-center justify-between pt-3 border-t border-gray-100">
                  <span className="text-gray-500 text-[11px] flex items-center gap-1">
                    <Clock size={10} />{timeAgo(project.created_at)}
                  </span>
                  <span className="text-primary text-xs font-medium flex items-center gap-1 group-hover:gap-1.5 transition-all">
                    View details <ChevronRight size={12} />
                  </span>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* List view */}
      {!loading && !error && filtered.length > 0 && view === 'list' && (
        <div className="card overflow-x-auto">
          <table className="w-full min-w-[560px]">
            <thead>
              <tr className="border-b border-gray-200">
                <th scope="col" className="text-left text-gray-500 text-xs font-medium px-4 py-2.5 bg-gray-50">Project</th>
                <th scope="col" className="text-left text-gray-500 text-xs font-medium px-4 py-2.5 bg-gray-50">Status</th>
                <th scope="col" className="text-left text-gray-500 text-xs font-medium px-4 py-2.5 bg-gray-50 hidden md:table-cell">Source</th>
                <th scope="col" className="text-left text-gray-500 text-xs font-medium px-4 py-2.5 bg-gray-50 hidden lg:table-cell">Language</th>
                <th scope="col" className="text-left text-gray-500 text-xs font-medium px-4 py-2.5 bg-gray-50">Created</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-100">
              {filtered.map((project) => {
                const sc = statusConfig[project.status] || statusConfig.pending;
                return (
                  <tr key={project.id} onClick={() => openProject(project)}
                    className="hover:bg-gray-50 transition-colors cursor-pointer">
                    <td className="px-4 py-3">
                      <div className="flex items-center gap-3">
                        <div className="w-8 h-8 rounded-lg bg-primary-50 flex items-center justify-center">
                          <Server size={14} className="text-primary" />
                        </div>
                        <div>
                          <p className="text-gray-800 text-sm font-medium">{project.name}</p>
                          <p className="text-gray-500 text-xs truncate max-w-[200px]">{project.description || '—'}</p>
                        </div>
                      </div>
                    </td>
                    <td className="px-4 py-3">
                      <span className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-xs font-medium ${sc.bg} ${sc.text}`}>
                        <span className={`w-1.5 h-1.5 rounded-full ${sc.dot}`} />{sc.label}
                        {project.status === 'analyzing' && <Loader size={10} className="animate-spin" />}
                      </span>
                    </td>
                    <td className="px-4 py-3 hidden md:table-cell">
                      <span className="text-gray-600 text-xs">{sourceTypeLabels[project.source_type] || project.source_type}</span>
                    </td>
                    <td className="px-4 py-3 hidden lg:table-cell">
                      <span className="text-gray-500 text-xs">{project.deployment_plan?.analysis?.language || '—'}</span>
                    </td>
                    <td className="px-4 py-3">
                      <span className="text-gray-500 text-xs flex items-center gap-1">
                        <Clock size={11} />{timeAgo(project.created_at)}
                      </span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {/* New Project Modal */}
      {showModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 backdrop-blur-sm">
          <div className="bg-white rounded-xl shadow-2xl w-full max-w-lg mx-4 p-6 max-h-[90vh] overflow-y-auto">
            <div className="flex items-center justify-between mb-5">
              <div className="flex items-center gap-3">
                <div className="w-10 h-10 rounded-xl bg-primary-50 flex items-center justify-center">
                  <FolderGit2 size={18} className="text-primary" />
                </div>
                <div>
                  <h2 className="section-title">New Project</h2>
                  <p className="text-gray-500 text-xs">Add a project to InfraGenie</p>
                </div>
              </div>
              <button onClick={() => { setShowModal(false); setFormError(''); clearUploadSelection(); }} className="text-gray-400 hover:text-gray-600 cursor-pointer">
                <X size={18} />
              </button>
            </div>
            <div className="space-y-4">
              <div>
                <label className="text-gray-500 text-xs font-medium block mb-1.5">Project Name <span className="text-red-500">*</span></label>
                <input type="text" placeholder="e.g. user-service" value={form.name}
                  onChange={(e) => { setForm({ ...form, name: e.target.value }); setFormError(''); }}
                  className="w-full bg-gray-50 border border-gray-200 rounded-lg px-3 py-2 text-sm text-gray-700 placeholder-gray-400 focus:outline-none focus:border-primary" />
              </div>
              <div>
                <label className="text-gray-500 text-xs font-medium block mb-1.5">Description</label>
                <textarea placeholder="What does this project do?" value={form.description}
                  onChange={(e) => setForm({ ...form, description: e.target.value })}
                  rows={2} className="w-full bg-gray-50 border border-gray-200 rounded-lg px-3 py-2 text-sm text-gray-700 placeholder-gray-400 focus:outline-none focus:border-primary resize-none" />
              </div>
              <div>
                <label className="text-gray-500 text-xs font-medium block mb-1.5">Source Type</label>
                <select value={form.source_type} onChange={(e) => {
                  const sourceType = e.target.value;
                  if (sourceType !== 'upload') clearUploadSelection();
                  setForm({ ...form, source_type: sourceType, github_url: '' });
                  setFormError('');
                }}
                  className="w-full bg-gray-50 border border-gray-200 rounded-lg px-3 py-2 text-sm text-gray-700 focus:outline-none focus:border-primary cursor-pointer">
                  <option value="upload">File Upload</option>
                  <option value="github">GitHub</option>
                </select>
              </div>
              {form.source_type === 'github' && (
                <div>
                  <label className="text-gray-500 text-xs font-medium block mb-1.5">GitHub URL <span className="text-red-500">*</span></label>
                  <input type="url" placeholder="https://github.com/org/repo" value={form.github_url}
                    onChange={(e) => { setForm({ ...form, github_url: e.target.value }); setFormError(''); }}
                    className="w-full bg-gray-50 border border-gray-200 rounded-lg px-3 py-2 text-sm text-gray-700 placeholder-gray-400 focus:outline-none focus:border-primary" />
                </div>
              )}
              {form.source_type === 'upload' && (
                <div>
                  <label className="text-gray-500 text-xs font-medium block mb-1.5">Project ZIP <span className="text-red-500">*</span></label>
                  <input
                    ref={fileInputRef}
                    type="file"
                    accept=".zip,application/zip,application/x-zip-compressed"
                    className="hidden"
                    onChange={(e) => handleFilePicked(e.target.files?.[0])}
                  />
                  <div
                    onClick={() => fileInputRef.current?.click()}
                    onDragOver={(e) => { e.preventDefault(); setUploadDragActive(true); }}
                    onDragLeave={() => setUploadDragActive(false)}
                    onDrop={(e) => {
                      e.preventDefault();
                      setUploadDragActive(false);
                      handleFilePicked(e.dataTransfer.files?.[0]);
                    }}
                    className={`w-full rounded-lg border-2 border-dashed px-3 py-5 text-center cursor-pointer transition-colors ${
                      uploadDragActive ? 'border-primary bg-primary-50' : 'border-gray-200 bg-gray-50 hover:border-gray-300'
                    }`}
                  >
                    {uploadFile ? (
                      <div className="flex items-center justify-center gap-2 text-sm text-gray-700">
                        <FileCode size={14} className="text-primary" />
                        <span className="font-medium truncate max-w-[220px]">{uploadFile.name}</span>
                        <span className="text-gray-500 text-xs">({(uploadFile.size / (1024 * 1024)).toFixed(1)} MB)</span>
                        <button
                          type="button"
                          onClick={(e) => { e.stopPropagation(); clearUploadSelection(); }}
                          className="text-gray-400 hover:text-red-500 cursor-pointer"
                        >
                          <X size={13} />
                        </button>
                      </div>
                    ) : (
                      <>
                        <p className="text-gray-500 text-xs">Click or drag a <b>.zip</b> file here</p>
                        <p className="text-gray-500 text-[11px] mt-1">Max {MAX_UPLOAD_MB}MB · .zip only</p>
                      </>
                    )}
                  </div>
                  {uploadCheckStatus === 'checking' && (
                    <p className="text-primary text-[10px] mt-1.5 flex items-center gap-1">
                      <Loader size={10} className="animate-spin" /> Checking ZIP contents…
                    </p>
                  )}
                  <p className="text-gray-500 text-[11px] mt-1.5 leading-relaxed">
                    Exclude dependency folders such as node_modules and Python virtual environments. Keep your source files, manifests, and lockfiles.
                  </p>
                </div>
              )}
              <div>
                <label className="text-gray-500 text-xs font-medium block mb-1.5">Infrastructure</label>
                <InfraProfilePicker value={form.infra_profile}
                  onChange={(infra_profile) => setForm({ ...form, infra_profile })} />
                <p className="text-gray-500 text-[11px] mt-1.5 leading-relaxed">
                  All generated artifacts (architecture, Terraform, CI/CD, cost) follow this choice.
                </p>
              </div>
              {formError && <p className="text-red-500 text-xs">{formError}</p>}
            </div>
            <div className="flex items-center justify-end gap-3 mt-6 pt-4 border-t border-gray-100">
              <button onClick={() => { setShowModal(false); setFormError(''); clearUploadSelection(); }}
                className="px-4 py-2 rounded-lg border border-gray-200 text-gray-500 text-sm font-medium hover:bg-gray-50 cursor-pointer transition-colors">
                Cancel
              </button>
              <button onClick={handleCreate} disabled={creating || uploadCheckStatus === 'checking'}
                className="btn btn-primary">
                {creating && <Loader size={13} className="animate-spin" />}
                {creating ? 'Creating…' : 'Create Project'}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Click-away for context menu */}
      {menuOpen && <div className="fixed inset-0 z-10" onClick={() => setMenuOpen(null)} />}

      {/* Project Detail Drawer */}
      {selectedProject && (
        <ProjectDrawer
          project={selectedProject}
          onClose={() => setSelectedProject(null)}
          onRefresh={(updated) => {
            handleRefresh(updated);
            // also reload list so card statuses update
            load();
          }}
        />
      )}
    </div>
  );
}
