/**
 * ProductionReadiness.tsx
 *
 * Shown inside AWS Discovery for a connected account:
 *  • Production readiness of a deployment: the user picks a project, and every
 *    check comes from that project's Terraform — whatever AWS services the
 *    template or the LLM chose (quotas, instance types, region availability,
 *    CloudFront, SES, service-linked roles…). Without a project, a baseline
 *    for the Basic / Scalable profile is checked.
 *  • AWS requests: quota increases, support cases, SES production access and
 *    direct fixes Infra Genie filed, tracked until AWS closes them, with AWS's
 *    replies and anything AWS is waiting on the user for.
 *
 * Nothing is filed without the user confirming it in ConfirmFixDialog.
 */

import { useCallback, useEffect, useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  CircleHelp,
  ClipboardCheck,
  Copy,
  ExternalLink,
  Hourglass,
  Layers,
  LifeBuoy,
  Loader2,
  MessageSquare,
  RefreshCw,
  Send,
  ShieldCheck,
  Wrench,
  X,
  XCircle,
} from 'lucide-react';
import {
  closeAWSRequest,
  fileAWSRequest,
  getAWSReadiness,
  listAWSRequests,
  listReadinessTargets,
  recordAWSConsoleCase,
  refreshAWSRequests,
  replyToAWSRequest,
  runAWSReadiness,
  type AWSRequestStatus,
  type AWSServiceRequest,
  type CloudAccountOut,
  type Readiness,
  type ReadinessCheck,
  type ReadinessCheckStatus,
  type ReadinessProjectOption,
  type ReadinessSelector,
} from '@/api';

// ── Formatting ────────────────────────────────────────────────────────────────

function formatDate(iso?: string | null): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (isNaN(d.getTime())) return '—';
  return d.toLocaleString('en-IN', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' });
}

const fmt = (n: number | null | undefined) =>
  n == null ? '?' : Number.isInteger(n) ? String(n) : String(Math.round(n * 100) / 100);

const errorText = (err: unknown, fallback: string) => (err instanceof Error && err.message ? err.message : fallback);

// ── Status presentation ───────────────────────────────────────────────────────

const CHECK_STATUS: Record<ReadinessCheckStatus, { label: string; badge: string; icon: React.ReactNode }> = {
  ok:            { label: 'Ready',         badge: 'badge-success', icon: <CheckCircle2 size={15} className="text-success" /> },
  warning:       { label: 'Low headroom',  badge: 'badge-warning', icon: <AlertTriangle size={15} className="text-warning" /> },
  action_needed: { label: 'Blocks deploy', badge: 'badge-danger',  icon: <XCircle size={15} className="text-danger" /> },
  in_progress:   { label: 'Requested',     badge: 'badge-info',    icon: <Hourglass size={15} className="text-info" /> },
  unknown:       { label: 'Not checked',   badge: 'badge-neutral', icon: <CircleHelp size={15} className="text-gray-400" /> },
};

const REQUEST_STATUS: Record<AWSRequestStatus, { label: string; badge: string }> = {
  submitted:       { label: 'Submitted',            badge: 'badge-info' },
  pending:         { label: 'AWS reviewing',        badge: 'badge-info' },
  case_opened:     { label: 'Support case open',    badge: 'badge-info' },
  action_required: { label: 'AWS needs your reply', badge: 'badge-warning' },
  awaiting_user:   { label: 'Waiting for you',      badge: 'badge-warning' },
  approved:        { label: 'Approved',             badge: 'badge-success' },
  resolved:        { label: 'Resolved',             badge: 'badge-success' },
  denied:          { label: 'Denied',               badge: 'badge-danger' },
  failed:          { label: 'Failed',               badge: 'badge-danger' },
  closed:          { label: 'Closed',               badge: 'badge-neutral' },
};

const CHANNEL_LABEL: Record<AWSServiceRequest['channel'], string> = {
  service_quotas: 'Service Quotas request',
  support_api: 'AWS Support case',
  console: 'AWS Support case (filed in console)',
  ses_api: 'SES production access request',
  direct: 'Created by Infra Genie',
};

function RequestStatusBadge({ status }: { status: AWSRequestStatus }) {
  const cfg = REQUEST_STATUS[status] ?? REQUEST_STATUS.pending;
  return <span className={`badge ${cfg.badge}`}>{cfg.label}</span>;
}

function CopyButton({ text, label = 'Copy' }: { text: string; label?: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      className="btn btn-secondary btn-sm"
      onClick={async () => {
        await navigator.clipboard.writeText(text);
        setCopied(true);
        setTimeout(() => setCopied(false), 1500);
      }}
    >
      {copied ? <ClipboardCheck size={13} /> : <Copy size={13} />}
      {copied ? 'Copied' : label}
    </button>
  );
}

// ── Target selection ──────────────────────────────────────────────────────────

const BASELINE_BASIC = 'baseline:basic';
const BASELINE_SCALABLE = 'baseline:scalable';

function toSelector(value: string): ReadinessSelector {
  if (value === BASELINE_BASIC) return { profile: 'basic' };
  if (value === BASELINE_SCALABLE) return { profile: 'scalable' };
  return { projectId: value };
}

// ── Confirm dialog ────────────────────────────────────────────────────────────

interface ConfirmFixDialogProps {
  account: CloudAccountOut;
  check: ReadinessCheck;
  selector: ReadinessSelector;
  onCancel: () => void;
  onFiled: (request: AWSServiceRequest) => void;
}

/** Shows exactly what will be filed or created in the user's AWS account, and files it on confirm. */
function ConfirmFixDialog({ account, check, selector, onCancel, onFiled }: ConfirmFixDialogProps) {
  const fix = check.fix!;
  const [desired, setDesired] = useState<number>(fix.desired_value ?? 0);
  const [inputs, setInputs] = useState<Record<string, string>>(
    Object.fromEntries((fix.inputs ?? []).map((i) => [i.name, i.value ?? ''])),
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const current = check.quota?.value ?? 0;
  const consoleCase = fix.type === 'support_case' && fix.channel === 'console';
  const missingInput = (fix.inputs ?? []).some((i) => i.required && !inputs[i.name]?.trim());

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && !busy && onCancel();
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [busy, onCancel]);

  const submit = async () => {
    setBusy(true);
    setError('');
    try {
      onFiled(await fileAWSRequest(account.id, {
        requirement_key: check.key,
        ...('projectId' in selector ? { project_id: selector.projectId } : { profile: selector.profile }),
        ...(fix.type === 'quota_increase' ? { desired_value: desired } : {}),
        ...(fix.inputs?.length ? { inputs } : {}),
      }));
    } catch (err) {
      setError(errorText(err, 'Could not file the request.'));
      setBusy(false);
    }
  };

  const confirmLabel =
    fix.type === 'quota_increase' ? `Request ${fmt(desired)}`
    : fix.type === 'auto_fix' ? 'Create it now'
    : fix.type === 'ses_production' ? 'Submit to SES'
    : consoleCase ? 'Prepare case'
    : 'Open support case';

  return createPortal(
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-gray-900/45 p-4"
      onClick={(e) => e.target === e.currentTarget && !busy && onCancel()}
    >
      <div role="dialog" aria-modal="true" aria-labelledby="confirm-fix-title"
           className="card flex max-h-[90vh] w-full max-w-xl flex-col overflow-hidden">
        <div className="flex items-start justify-between gap-3 border-b border-gray-200 px-5 py-4">
          <div>
            <h2 id="confirm-fix-title" className="section-title">{fix.label}</h2>
            <p className="mt-0.5 text-xs text-gray-500">
              {check.title} · AWS account <span className="font-mono">{account.account_id}</span> · {account.region}
            </p>
          </div>
          <button className="btn btn-ghost btn-sm btn-icon" onClick={onCancel} disabled={busy} aria-label="Close">
            <X size={16} />
          </button>
        </div>

        <div className="space-y-4 overflow-y-auto px-5 py-4 text-sm">
          <p className="leading-6 text-gray-700">{fix.description}</p>

          {fix.type === 'quota_increase' && check.quota && (
            <div className="rounded-[10px] border border-gray-200 bg-gray-50 p-3.5">
              <p className="text-xs font-medium text-gray-500">{check.quota.name}</p>
              <div className="mt-2 flex flex-wrap items-center gap-3">
                <span className="text-gray-700">Current quota <b className="tabular-nums">{fmt(current)}</b></span>
                <ChevronRight size={14} className="text-gray-400" />
                <label className="flex items-center gap-2 text-gray-700">
                  New quota
                  <input type="number" className="input w-28" min={Math.floor(current) + 1} value={desired}
                         onChange={(e) => setDesired(Number(e.target.value))} />
                </label>
              </div>
              <p className="mt-2 text-xs text-gray-500">
                {check.quota.usage != null && `Using ${fmt(check.quota.usage)} today; `}
                this deployment needs {fmt(check.quota.needed)}.
                {check.quota.recommended
                  ? ` ${fmt(check.quota.recommended)} is recommended for production traffic.`
                  : ' The suggested value leaves room for a second deployment.'}
              </p>
            </div>
          )}

          {(fix.inputs ?? []).map((input) => (
            <label key={input.name} className="block">
              <span className="text-xs font-medium text-gray-600">
                {input.label}{input.required && <span className="text-danger"> *</span>}
              </span>
              {input.options ? (
                <select className="input mt-1 w-full" value={inputs[input.name]}
                        onChange={(e) => setInputs((v) => ({ ...v, [input.name]: e.target.value }))}>
                  {input.options.map((o) => <option key={o} value={o}>{o}</option>)}
                </select>
              ) : input.multiline ? (
                <textarea className="input mt-1 w-full font-mono text-xs leading-5" rows={10} value={inputs[input.name]}
                          placeholder={input.placeholder}
                          onChange={(e) => setInputs((v) => ({ ...v, [input.name]: e.target.value }))} />
              ) : (
                <input className="input mt-1 w-full" value={inputs[input.name]} placeholder={input.placeholder}
                       onChange={(e) => setInputs((v) => ({ ...v, [input.name]: e.target.value }))} />
              )}
            </label>
          ))}

          {consoleCase && (
            <p className="rounded-[10px] border border-amber-200 bg-amber-50 px-3 py-2 text-xs leading-5 text-amber-900">
              AWS only accepts this from the AWS console on the Basic support plan. After you confirm, Infra Genie
              keeps this text ready to copy, links you to the right AWS form, and tracks the case once you enter its ID.
            </p>
          )}

          {error && (
            <div className="flex items-start gap-2 rounded-[10px] border border-red-200 bg-danger-bg p-3 text-sm text-danger" role="alert">
              <XCircle size={16} className="mt-0.5 shrink-0" />
              <span>{error}</span>
            </div>
          )}
        </div>

        <div className="flex justify-end gap-2 border-t border-gray-200 bg-gray-50 px-5 py-3">
          <button className="btn btn-secondary btn-sm" onClick={onCancel} disabled={busy}>Cancel</button>
          <button
            className="btn btn-primary btn-sm"
            onClick={submit}
            disabled={busy || missingInput || (fix.type === 'quota_increase' && !(desired > current))}
          >
            {busy ? <Loader2 size={14} className="animate-spin" /> : <ShieldCheck size={14} />}
            {busy ? 'Filing…' : confirmLabel}
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}

// ── Readiness check row ───────────────────────────────────────────────────────

function CheckRow({ check, onFix }: { check: ReadinessCheck; onFix: (check: ReadinessCheck) => void }) {
  const [showWhy, setShowWhy] = useState(false);
  const cfg = CHECK_STATUS[check.status] ?? CHECK_STATUS.unknown;
  const q = check.quota;
  const usedPct = q && q.value > 0 ? Math.min(100, ((q.usage ?? 0) / q.value) * 100) : 0;
  const neededPct = q && q.value > 0 ? Math.min(100 - usedPct, (q.needed / q.value) * 100) : 0;
  const openRequest = check.request && check.request.is_open ? check.request : null;

  return (
    <li className="flex flex-col gap-3 px-4 py-3.5 sm:flex-row sm:items-start sm:justify-between">
      <div className="flex min-w-0 gap-3">
        <span className="mt-0.5 shrink-0">{cfg.icon}</span>
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <p className="text-sm font-medium text-gray-900">{check.title}</p>
            <span className={`badge ${cfg.badge}`}>{cfg.label}</span>
          </div>
          <p className="mt-0.5 text-[13px] text-gray-700">{check.summary}</p>
          {q && q.value > 0 && (
            <div className="mt-2 h-1.5 w-full max-w-xs overflow-hidden rounded-full bg-gray-100" aria-hidden>
              <div className="flex h-full">
                <div className="h-full bg-gray-400" style={{ width: `${usedPct}%` }} />
                <div className={`h-full ${check.status === 'action_needed' ? 'bg-red-400' : 'bg-primary/60'}`}
                     style={{ width: `${neededPct}%` }} />
              </div>
            </div>
          )}
          {check.detail && <p className="mt-1 text-xs text-gray-500">{check.detail}</p>}
          {openRequest && (
            <p className="mt-1.5 flex flex-wrap items-center gap-1.5 text-xs text-info">
              <Hourglass size={12} /> Tracking: <RequestStatusBadge status={openRequest.status} />
              {openRequest.display_case_id && <span className="font-mono">case {openRequest.display_case_id}</span>}
            </p>
          )}
          {q?.pending_aws_request && !openRequest && (
            <p className="mt-1.5 text-xs text-info">
              An increase to {fmt(q.pending_aws_request.desired_value)} is already pending in AWS (filed outside Infra Genie).
            </p>
          )}
          <button className="mt-1 inline-flex items-center gap-1 text-xs text-gray-500 hover:text-gray-700"
                  onClick={() => setShowWhy((v) => !v)} aria-expanded={showWhy}>
            {showWhy ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
            Why this is checked{check.used_by.length > 0 && ` · ${check.used_by.length} resource${check.used_by.length > 1 ? 's' : ''}`}
          </button>
          {showWhy && (
            <div className="mt-1.5 space-y-1.5 rounded-lg bg-gray-50 px-3 py-2 text-xs text-gray-600">
              <p>{check.why}</p>
              {check.notes.length > 0 && (
                <ul className="list-disc space-y-0.5 pl-4">{check.notes.map((n) => <li key={n}>{n}</li>)}</ul>
              )}
              {check.used_by.length > 0 && (
                <p className="flex flex-wrap gap-1">
                  {check.used_by.map((a) => (
                    <code key={a} className="rounded bg-white px-1.5 py-0.5 font-mono text-[11px] text-gray-700 ring-1 ring-gray-200">{a}</code>
                  ))}
                </p>
              )}
            </div>
          )}
        </div>
      </div>
      <div className="flex shrink-0 gap-2 sm:pl-4">
        {check.fix && check.fix.type !== 'manual' && !openRequest && (
          <button className={`btn btn-sm ${check.status === 'action_needed' ? 'btn-primary' : 'btn-secondary'}`}
                  onClick={() => onFix(check)}>
            {check.fix.type === 'support_case' ? <LifeBuoy size={14} /> : <Wrench size={14} />}
            {check.fix.label}
          </button>
        )}
        {check.fix?.type === 'manual' && <span className="max-w-[220px] text-xs text-gray-500">{check.fix.label}</span>}
        {q && (
          <a href={q.console_url} target="_blank" rel="noreferrer" className="btn btn-ghost btn-sm" title="Open in AWS Service Quotas">
            <ExternalLink size={13} />
          </a>
        )}
      </div>
    </li>
  );
}

// ── Request card ──────────────────────────────────────────────────────────────

function RequestCard({ request, onChange }: { request: AWSServiceRequest; onChange: (r: AWSServiceRequest) => void }) {
  const [open, setOpen] = useState(request.needs_user || request.is_open);
  const [reply, setReply] = useState('');
  const [caseId, setCaseId] = useState('');
  const [busy, setBusy] = useState<'reply' | 'case' | 'close' | null>(null);
  const [error, setError] = useState('');

  const run = async (kind: 'reply' | 'case' | 'close', action: () => Promise<AWSServiceRequest>) => {
    setBusy(kind);
    setError('');
    try {
      onChange(await action());
      if (kind === 'reply') setReply('');
    } catch (err) {
      setError(errorText(err, 'That did not work. Try again.'));
    } finally {
      setBusy(null);
    }
  };

  const canReplyHere = request.aws_case_id && request.channel !== 'console';

  return (
    <div className={`card overflow-hidden ${request.needs_user ? 'border-amber-300' : ''}`}>
      <button className="flex w-full items-center justify-between gap-3 px-4 py-3 text-left transition-colors hover:bg-gray-50"
              onClick={() => setOpen((v) => !v)} aria-expanded={open}>
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <p className="text-sm font-medium text-gray-900">{request.title}</p>
            <RequestStatusBadge status={request.status} />
          </div>
          <p className="mt-0.5 text-xs text-gray-500">
            {CHANNEL_LABEL[request.channel] ?? request.channel}
            {request.desired_value != null && ` · ${fmt(request.current_value)} → ${fmt(request.desired_value)}`}
            {request.display_case_id && <> · case <span className="font-mono">{request.display_case_id}</span></>}
            {' · '}filed {formatDate(request.created_at)}
            {request.last_checked_at && request.is_open && ` · checked ${formatDate(request.last_checked_at)}`}
          </p>
        </div>
        {open ? <ChevronDown size={16} className="shrink-0 text-gray-400" /> : <ChevronRight size={16} className="shrink-0 text-gray-400" />}
      </button>

      {open && (
        <div className="space-y-4 border-t border-gray-200 px-4 py-4">
          {/* Basic support plan: user files our text in the console, then gives us the case ID. */}
          {request.status === 'awaiting_user' && request.channel === 'console' && (
            <div className="space-y-3 rounded-[10px] border border-amber-200 bg-amber-50 p-3.5 text-[13px] text-amber-950">
              <p className="font-medium">Three steps, about two minutes:</p>
              <ol className="list-decimal space-y-2 pl-5">
                <li>
                  Signed in to this AWS account, open AWS Support Center:{' '}
                  {request.create_case_url && (
                    <a href={request.create_case_url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 font-medium underline">
                      Create case <ExternalLink size={12} />
                    </a>
                  )}{' '}
                  Choose <b>Account and billing</b>.
                </li>
                <li className="space-y-2">
                  <span>Paste the subject and message Infra Genie prepared:</span>
                  <div className="flex flex-wrap gap-2">
                    {request.subject && <CopyButton text={request.subject} label="Copy subject" />}
                    {request.body && <CopyButton text={request.body} label="Copy message" />}
                  </div>
                </li>
                <li className="space-y-2">
                  <span>Submit it and enter the case ID AWS shows you:</span>
                  <div className="flex gap-2">
                    <input className="input w-48 bg-white font-mono" placeholder="e.g. 171234567800123" value={caseId}
                           onChange={(e) => setCaseId(e.target.value)} />
                    <button className="btn btn-primary btn-sm" disabled={!caseId.trim() || busy !== null}
                            onClick={() => run('case', () => recordAWSConsoleCase(request.id, caseId.trim()))}>
                      {busy === 'case' ? <Loader2 size={14} className="animate-spin" /> : <CheckCircle2 size={14} />}
                      Start tracking
                    </button>
                  </div>
                </li>
              </ol>
            </div>
          )}

          {request.status === 'action_required' && (
            <div className="flex items-start gap-2 rounded-[10px] border border-amber-200 bg-amber-50 px-3 py-2.5 text-[13px] text-amber-950">
              <AlertTriangle size={15} className="mt-0.5 shrink-0 text-amber-600" />
              <span>
                AWS replied and is waiting for your answer. Read their message below and reply
                {canReplyHere ? ' here.' : ' in AWS Support Center.'}
              </span>
            </div>
          )}

          {request.error && (
            <p className="rounded-[10px] border border-red-200 bg-danger-bg px-3 py-2 text-[13px] text-danger">{request.error}</p>
          )}

          {request.communications.length > 0 && (
            <div>
              <p className="mb-2 flex items-center gap-1.5 text-xs font-medium uppercase tracking-wide text-gray-500">
                <MessageSquare size={13} /> Conversation with AWS
              </p>
              <ul className="space-y-2">
                {request.communications.map((c, i) => (
                  <li key={`${c.at}-${i}`}
                      className={`rounded-[10px] border px-3 py-2.5 text-[13px] ${c.from_aws ? 'border-blue-200 bg-info-bg' : 'border-gray-200 bg-white'}`}>
                    <p className="mb-1 text-xs text-gray-500">
                      <span className="font-medium text-gray-700">{c.from_aws ? 'AWS Support' : 'You'}</span> · {formatDate(c.at)}
                    </p>
                    <p className="whitespace-pre-wrap leading-5 text-gray-800">{c.body}</p>
                  </li>
                ))}
              </ul>
            </div>
          )}

          {canReplyHere && request.is_open && (
            <div className="space-y-2">
              <textarea className="input w-full text-[13px]" rows={3} placeholder="Reply to AWS Support…"
                        value={reply} onChange={(e) => setReply(e.target.value)} />
              <div className="flex justify-end">
                <button className="btn btn-primary btn-sm" disabled={!reply.trim() || busy !== null}
                        onClick={() => run('reply', () => replyToAWSRequest(request.id, reply.trim()))}>
                  {busy === 'reply' ? <Loader2 size={14} className="animate-spin" /> : <Send size={14} />}
                  Send to AWS
                </button>
              </div>
            </div>
          )}

          {request.events.length > 0 && (
            <div>
              <p className="mb-2 text-xs font-medium uppercase tracking-wide text-gray-500">Timeline</p>
              <ol className="space-y-1.5 border-l border-gray-200 pl-4">
                {request.events.map((e, i) => (
                  <li key={`${e.at}-${i}`} className="relative text-[13px] text-gray-700">
                    <span className="absolute -left-[21px] top-1.5 h-2 w-2 rounded-full bg-gray-300" aria-hidden />
                    <span className="text-xs text-gray-400">{formatDate(e.at)}</span> — {e.message}
                  </li>
                ))}
              </ol>
            </div>
          )}

          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-gray-100 pt-3">
            <div className="flex flex-wrap gap-2 text-xs">
              {request.case_url && (
                <a href={request.case_url} target="_blank" rel="noreferrer" className="btn btn-ghost btn-sm">
                  <ExternalLink size={13} /> View case in AWS
                </a>
              )}
            </div>
            {request.is_open && (
              <div className="flex gap-2">
                <button className="btn btn-ghost btn-sm" disabled={busy !== null}
                        onClick={() => run('close', () => closeAWSRequest(request.id, true))}>
                  Mark resolved
                </button>
                <button className="btn btn-ghost btn-sm" disabled={busy !== null}
                        onClick={() => window.confirm('Stop tracking this request? Nothing is changed or cancelled in AWS.')
                          && run('close', () => closeAWSRequest(request.id, false))}>
                  Stop tracking
                </button>
              </div>
            )}
          </div>

          {error && <p className="text-xs font-medium text-danger" role="alert">{error}</p>}
        </div>
      )}
    </div>
  );
}

// ── Services used ─────────────────────────────────────────────────────────────

function ServicesList({ readiness }: { readiness: Readiness }) {
  const [open, setOpen] = useState(false);
  if (!readiness.services.length) return null;
  return (
    <section className="card overflow-hidden">
      <button className="flex w-full items-center justify-between px-4 py-2.5 text-left hover:bg-gray-50"
              onClick={() => setOpen((v) => !v)} aria-expanded={open}>
        <span className="flex items-center gap-2 text-sm font-medium text-gray-800">
          <Layers size={15} className="text-gray-500" />
          AWS services this deployment uses
          <span className="badge badge-neutral">{readiness.services.length}</span>
          <span className="text-xs font-normal text-gray-500">{readiness.target.resource_count} resources</span>
        </span>
        {open ? <ChevronDown size={16} className="text-gray-400" /> : <ChevronRight size={16} className="text-gray-400" />}
      </button>
      {!open && (
        <p className="flex flex-wrap gap-1.5 border-t border-gray-100 px-4 py-2.5">
          {readiness.services.map((s) => (
            <span key={s.key} className={`badge ${s.available === false ? 'badge-danger' : 'badge-neutral'}`}>
              {s.label} · {s.resource_count}
            </span>
          ))}
        </p>
      )}
      {open && (
        <ul className="divide-y divide-gray-100 border-t border-gray-200">
          {readiness.services.map((s) => (
            <li key={s.key} className="flex flex-col gap-1 px-4 py-2.5 sm:flex-row sm:items-start sm:justify-between">
              <div className="min-w-0">
                <p className="text-[13px] font-medium text-gray-900">{s.label}</p>
                <p className="mt-0.5 truncate font-mono text-[11px] text-gray-500" title={s.resources.join(', ')}>
                  {s.resources.join(', ')}
                </p>
              </div>
              <span className={`badge shrink-0 ${s.available === false ? 'badge-danger' : s.available ? 'badge-success' : 'badge-neutral'}`}>
                {s.available === false ? `Not in ${readiness.region}` : s.available ? `Available in ${readiness.region}` : 'Global / not region-specific'}
              </span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

// ── Panel ─────────────────────────────────────────────────────────────────────

const OVERALL: Record<Readiness['overall'], { title: string; tone: string; icon: React.ReactNode }> = {
  not_checked: {
    title: 'Not checked against AWS yet',
    tone: 'border-gray-200 bg-gray-50 text-gray-700',
    icon: <CircleHelp size={18} />,
  },
  ready: {
    title: 'This account is ready for this deployment',
    tone: 'border-green-200 bg-success-bg text-success',
    icon: <CheckCircle2 size={18} />,
  },
  ready_with_warnings: {
    title: 'Ready to deploy, with warnings',
    tone: 'border-amber-200 bg-amber-50 text-amber-900',
    icon: <AlertTriangle size={18} />,
  },
  waiting_on_aws: {
    title: 'Waiting on AWS for requested changes',
    tone: 'border-blue-200 bg-info-bg text-info',
    icon: <Hourglass size={18} />,
  },
  blocked: {
    title: 'This deployment would fail in this account right now',
    tone: 'border-red-200 bg-danger-bg text-danger',
    icon: <XCircle size={18} />,
  },
};

interface ProductionReadinessPanelProps {
  account: CloudAccountOut;
  /** Changes after a discovery scan (which re-runs the readiness check). */
  refreshKey: number;
}

export default function ProductionReadinessPanel({ account, refreshKey }: ProductionReadinessPanelProps) {
  const [projects, setProjects] = useState<ReadinessProjectOption[] | null>(null);
  const [targetValue, setTargetValue] = useState<string>('');
  const [readiness, setReadiness] = useState<Readiness | null>(null);
  const [requests, setRequests] = useState<AWSServiceRequest[]>([]);
  const [loading, setLoading] = useState(true);
  const [checking, setChecking] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [error, setError] = useState('');
  const [confirming, setConfirming] = useState<ReadinessCheck | null>(null);
  const [showClosed, setShowClosed] = useState(false);

  // Projects that can be checked; default to the most recent one with Terraform.
  useEffect(() => {
    listReadinessTargets(account.id)
      .then((list) => {
        setProjects(list);
        setTargetValue((current) =>
          current || list.find((p) => p.resource_count > 0)?.project_id || BASELINE_SCALABLE);
      })
      .catch(() => {
        setProjects([]);
        setTargetValue((current) => current || BASELINE_SCALABLE);
      });
  }, [account.id, refreshKey]);

  const selector = useMemo(() => (targetValue ? toSelector(targetValue) : null), [targetValue]);

  const load = useCallback(async (quiet = false) => {
    if (!selector) return;
    if (!quiet) setLoading(true);
    try {
      const [r, reqs] = await Promise.all([getAWSReadiness(account.id, selector), listAWSRequests(account.id)]);
      setReadiness(r.readiness);
      setRequests(reqs);
      if (!quiet) setError('');
    } catch (err) {
      if (!quiet) {
        setReadiness(null);
        setError(errorText(err, 'Could not load production readiness.'));
      }
    } finally {
      if (!quiet) setLoading(false);
    }
  }, [account.id, selector]);

  useEffect(() => { void load(); }, [load, refreshKey]);

  // The server re-checks open requests in the background; pick up its results.
  const hasOpen = requests.some((r) => r.is_open);
  useEffect(() => {
    if (!hasOpen) return;
    const timer = window.setInterval(() => void load(true), 60_000);
    return () => window.clearInterval(timer);
  }, [hasOpen, load]);

  const runCheck = async () => {
    if (!selector) return;
    setChecking(true);
    setError('');
    try {
      setReadiness((await runAWSReadiness(account.id, selector)).readiness);
    } catch (err) {
      setError(errorText(err, 'The readiness check failed.'));
    } finally {
      setChecking(false);
    }
  };

  const syncWithAWS = async () => {
    setSyncing(true);
    setError('');
    try {
      setRequests(await refreshAWSRequests(account.id));
      if (selector) setReadiness((await getAWSReadiness(account.id, selector)).readiness);
    } catch (err) {
      setError(errorText(err, 'Could not reach AWS for updates.'));
    } finally {
      setSyncing(false);
    }
  };

  const onFiled = async (request: AWSServiceRequest) => {
    setConfirming(null);
    setRequests((prev) => [request, ...prev.filter((r) => r.id !== request.id)]);
    await load(true);
  };

  const onRequestChange = (updated: AWSServiceRequest) => {
    setRequests((prev) => prev.map((r) => (r.id === updated.id ? updated : r)));
    void load(true);
  };

  const grouped = useMemo(() => {
    const order: ReadinessCheckStatus[] = ['action_needed', 'in_progress', 'warning', 'unknown', 'ok'];
    const checks = [...(readiness?.checks ?? [])].sort((a, b) => order.indexOf(a.status) - order.indexOf(b.status));
    const map = new Map<string, ReadinessCheck[]>();
    checks.forEach((c) => map.set(c.category, [...(map.get(c.category) ?? []), c]));
    return [...map.entries()];
  }, [readiness]);

  const openRequests = requests.filter((r) => r.is_open);
  const closedRequests = requests.filter((r) => !r.is_open);
  const overall = readiness ? OVERALL[readiness.overall] : null;
  const blocking = readiness?.counts.action_needed ?? 0;
  const target = readiness?.target;
  const notChecked = readiness?.overall === 'not_checked' || (readiness?.counts.unknown ?? 0) > 0;

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 className="section-title">Production readiness</h3>
          <p className="mt-0.5 max-w-2xl text-xs text-gray-500">
            Everything the chosen deployment's Terraform will create, checked against this account in {account.region}:
            quotas, instance types, service availability and account restrictions.
            {readiness?.checked_at && ` Checked ${formatDate(readiness.checked_at)}.`}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <label className="flex items-center gap-2 text-xs text-gray-600">
            <span className="whitespace-nowrap">Deployment</span>
            <select className="input h-8 max-w-[260px] py-0 text-[13px]" value={targetValue}
                    onChange={(e) => setTargetValue(e.target.value)} disabled={projects === null}>
              {projects && projects.length > 0 && (
                <optgroup label="Projects (their Terraform)">
                  {projects.map((p) => (
                    <option key={p.project_id} value={p.project_id} disabled={p.resource_count === 0}>
                      {p.project_name}
                      {p.resource_count > 0 ? ` · ${p.services.length} services · ${p.infra_profile}` : ' · not analyzed yet'}
                    </option>
                  ))}
                </optgroup>
              )}
              <optgroup label="No project yet: typical web app">
                <option value={BASELINE_SCALABLE}>Scalable production baseline</option>
                <option value={BASELINE_BASIC}>Basic baseline</option>
              </optgroup>
            </select>
          </label>
          <button onClick={runCheck} disabled={checking || !selector} className="btn btn-secondary btn-sm">
            {checking ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />}
            {checking ? 'Checking…' : 'Re-check'}
          </button>
        </div>
      </div>

      {target && (
        <p className="text-xs text-gray-500">
          {target.kind === 'project'
            ? <>Checking <b className="text-gray-700">{target.project_name}</b> ({target.profile_label.toLowerCase()}) from its{' '}
                {target.terraform_source === 'deployment_plan' ? 'latest deployment plan' : 'project analysis'} Terraform:
                {' '}{target.resource_count} resources across {readiness?.services.length ?? 0} AWS services.</>
            : <>Checking a typical {target.profile_label.toLowerCase()} web app (frontend, API, database). Pick a project to check its real Terraform.</>}
        </p>
      )}

      {error && (
        <div className="flex items-start gap-2 rounded-[10px] border border-red-200 bg-danger-bg p-3 text-sm text-danger" role="alert">
          <XCircle size={16} className="mt-0.5 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {loading ? (
        <div className="flex items-center gap-2 py-4 text-sm text-gray-500"><Loader2 size={15} className="animate-spin" /> Loading readiness…</div>
      ) : readiness && (
        <>
          {overall && (
            <div className={`flex items-start gap-3 rounded-[10px] border px-4 py-3 ${overall.tone}`} role="status">
              <span className="mt-0.5 shrink-0">{overall.icon}</span>
              <div className="min-w-0 flex-1 text-[13px] leading-5">
                <p className="font-semibold">{overall.title}</p>
                <p className="opacity-90">
                  {readiness.overall === 'not_checked'
                    ? 'Run the check to compare what this deployment needs with what the account allows.'
                    : blocking > 0
                      ? `${blocking} item${blocking > 1 ? 's' : ''} below must be fixed first. Choose the fix and confirm; Infra Genie files the request with AWS and tracks it here.`
                      : readiness.overall === 'waiting_on_aws'
                        ? 'Infra Genie is tracking your requests with AWS and re-checks them automatically.'
                        : `${readiness.counts.ok} of ${readiness.checks.length} checks passed.`}
                  {readiness.support_api === false && readiness.overall !== 'not_checked'
                    && ' Your account is on the Basic support plan, so support cases are filed from the AWS console with text Infra Genie prepares.'}
                </p>
              </div>
              {notChecked && (
                <button onClick={runCheck} disabled={checking} className="btn btn-primary btn-sm shrink-0">
                  {checking ? <Loader2 size={14} className="animate-spin" /> : <ShieldCheck size={14} />} Check now
                </button>
              )}
            </div>
          )}

          <ServicesList readiness={readiness} />

          {grouped.map(([category, checks]) => (
            <section key={category} className="card overflow-hidden" aria-label={category}>
              <h4 className="border-b border-gray-200 bg-gray-50 px-4 py-2 text-xs font-medium uppercase tracking-wide text-gray-500">
                {category}
              </h4>
              <ul className="divide-y divide-gray-100">
                {checks.map((check) => <CheckRow key={check.key} check={check} onFix={setConfirming} />)}
              </ul>
            </section>
          ))}

          {readiness.checks.length === 0 && readiness.overall !== 'not_checked' && (
            <p className="text-sm text-gray-500">
              Nothing in this deployment depends on an account limit or restriction Infra Genie knows how to check.
            </p>
          )}

          {readiness.assumptions.length > 0 && (
            <details className="rounded-[10px] border border-gray-200 bg-white px-4 py-2.5 text-xs text-gray-600">
              <summary className="cursor-pointer font-medium text-gray-700">
                {readiness.assumptions.length} part{readiness.assumptions.length > 1 ? 's' : ''} of the Terraform could not be read exactly
              </summary>
              <ul className="mt-2 list-disc space-y-0.5 pl-4">{readiness.assumptions.map((a) => <li key={a}>{a}</li>)}</ul>
            </details>
          )}
        </>
      )}

      {/* Requests filed with AWS */}
      {requests.length > 0 && (
        <section className="space-y-2.5" aria-labelledby="aws-requests-heading">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 id="aws-requests-heading" className="section-title flex items-center gap-2">
              Requests with AWS
              {openRequests.length > 0 && <span className="badge badge-info">{openRequests.length} open</span>}
            </h3>
            {openRequests.length > 0 && (
              <button onClick={syncWithAWS} disabled={syncing} className="btn btn-secondary btn-sm">
                {syncing ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />}
                {syncing ? 'Checking AWS…' : 'Check AWS for updates'}
              </button>
            )}
          </div>
          {openRequests.length > 0 && (
            <p className="text-xs text-gray-500">Open requests are re-checked with AWS automatically every 10 minutes.</p>
          )}
          {openRequests.map((r) => <RequestCard key={r.id} request={r} onChange={onRequestChange} />)}
          {closedRequests.length > 0 && (
            <>
              <button className="btn btn-ghost btn-sm" onClick={() => setShowClosed((v) => !v)} aria-expanded={showClosed}>
                {showClosed ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                {closedRequests.length} completed request{closedRequests.length > 1 ? 's' : ''}
              </button>
              {showClosed && closedRequests.map((r) => <RequestCard key={r.id} request={r} onChange={onRequestChange} />)}
            </>
          )}
        </section>
      )}

      {confirming?.fix && selector && (
        <ConfirmFixDialog account={account} check={confirming} selector={selector}
                          onCancel={() => setConfirming(null)} onFiled={onFiled} />
      )}
    </div>
  );
}
