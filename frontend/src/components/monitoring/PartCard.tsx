/** One part of the app (frontend or backend): state, last 24 hours, health address. */
import { useState, type FormEvent } from 'react';
import { ExternalLink, Globe, Loader2, Pencil, Server } from 'lucide-react';
import { setMonitorPath, type MonitorPart } from '@/api';
import { STATUS, dateTime, elapsed, millis, percent } from './format';

function Timeline({ part }: { part: MonitorPart }) {
  const cells = part.timeline ?? [];
  const failed = cells.reduce((n, c) => n + c.failed, 0);
  return (
    <div>
      <div className="flex h-8 gap-0.5" role="img" aria-label={`Last 24 hours: ${failed} failed checks`}>
        {cells.map((c) => {
          const tone = !c.checks ? 'bg-gray-200' : c.failed === c.checks ? 'bg-red-500' : c.failed ? 'bg-amber-500' : 'bg-emerald-500';
          const text = !c.checks ? 'not checked' : c.failed ? `${c.failed} of ${c.checks} checks failed` : `all ${c.checks} checks passed`;
          return <span key={c.t} title={`${dateTime(c.t * 1000)}: ${text}`} className={`h-full min-w-0 flex-1 rounded-xs transition-opacity hover:opacity-70 ${tone}`} />;
        })}
      </div>
      <div className="mt-1 flex justify-between text-xs text-gray-500"><span>24 hours ago</span><span>Now</span></div>
    </div>
  );
}

function HealthAddress({ projectId, part, canManage, onSaved }: {
  projectId: string; part: MonitorPart; canManage: boolean; onSaved: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [path, setPath] = useState(part.path);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [failedPath, setFailedPath] = useState<string | null>(null);

  const save = async (value: string | null, force = false) => {
    setBusy(true);
    setMessage('');
    try {
      const r = await setMonitorPath(projectId, part.key, value, force);
      setFailedPath(r.saved ? null : value);
      if (r.saved) {
        setEditing(false);
        onSaved();
      } else setMessage(`Not saved. ${r.error ?? 'The address did not answer.'}`);
    } catch (e) {
      setMessage(e instanceof Error ? e.message : 'Could not save.');
    } finally {
      setBusy(false);
    }
  };
  const submit = (e: FormEvent) => { e.preventDefault(); void save(path.trim()); };

  if (!editing) {
    return (
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0 text-[13px] leading-5">
          <p className="text-gray-500">Address checked: <span className="break-all font-mono text-gray-800">{part.path}</span></p>
          <p className="text-gray-500">
            {part.custom_path ? 'Chosen by your team. Error answers count as down.'
              : part.strict ? 'Chosen automatically. Error answers count as down.'
              : 'Chosen automatically. Any answer except a server error counts as up.'}
          </p>
        </div>
        {canManage && (
          <button type="button" className="btn btn-ghost btn-sm shrink-0" onClick={() => { setPath(part.path); setMessage(''); setFailedPath(null); setEditing(true); }}>
            <Pencil size={13} /> Change
          </button>
        )}
      </div>
    );
  }
  return (
    <form onSubmit={submit} className="space-y-2">
      <label className="label mb-0!" htmlFor={`path-${part.key}`}>Address to check</label>
      <input id={`path-${part.key}`} className="input font-mono" value={path} onChange={(e) => setPath(e.target.value)} placeholder="/health" maxLength={300} autoFocus required />
      <p className="text-xs text-gray-500">A page that answers only when this part works. It is tried before it is saved.</p>
      {message && <p className="text-[13px] text-danger" role="alert">{message}</p>}
      <div className="flex flex-wrap gap-2">
        <button type="submit" disabled={busy} className="btn btn-primary btn-sm">{busy && <Loader2 size={13} className="animate-spin" />} Test and save</button>
        {failedPath !== null && failedPath === path.trim() && <button type="button" disabled={busy} className="btn btn-secondary btn-sm" onClick={() => void save(failedPath, true)}>Save anyway</button>}
        {part.custom_path && <button type="button" disabled={busy} className="btn btn-secondary btn-sm" onClick={() => void save(null)}>Use automatic</button>}
        <button type="button" disabled={busy} className="btn btn-ghost btn-sm" onClick={() => setEditing(false)}>Cancel</button>
      </div>
    </form>
  );
}

export default function PartCard({ projectId, part, canManage, onSaved }: {
  projectId: string; part: MonitorPart; canManage: boolean; onSaved: () => void;
}) {
  const Icon = part.key === 'frontend' ? Globe : Server;
  const s = STATUS[part.status];
  return (
    <section className="card flex flex-col gap-4 p-5">
      <div className="flex items-start gap-3">
        <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg text-white" style={{ background: `var(--viz-${part.key})` }}><Icon size={18} /></span>
        <div className="min-w-0 flex-1">
          <h4 className="text-[15px] font-semibold leading-5 text-gray-900">{part.label}</h4>
          <a href={part.url} target="_blank" rel="noopener noreferrer" className="inline-flex max-w-full items-center gap-1 text-[13px] text-info hover:underline">
            <span className="truncate">{part.url.replace(/^https?:\/\//, '')}</span><ExternalLink size={12} className="shrink-0" />
          </a>
        </div>
        <span className={`badge ${s.badge}`}><span className={`h-1.5 w-1.5 rounded-full ${s.dot}`} />{s.label}{part.since && part.status === 'down' ? ` for ${elapsed(part.since)}` : ''}</span>
      </div>
      {part.reason && <p className={`text-[13px] leading-5 ${part.status === 'down' ? 'text-danger' : 'text-gray-600'}`}>{part.status === 'up' && 'The last check failed once: '}{part.reason}</p>}
      <Timeline part={part} />
      <dl className="grid grid-cols-3 gap-3">
        {([['Uptime 24 h', percent(part.uptime_24h)], ['Uptime 7 days', percent(part.uptime_7d)], ['Average answer', millis(part.average_ms)]] as const).map(([label, value]) => (
          <div key={label}><dt className="text-xs text-gray-500">{label}</dt><dd className="text-base font-semibold tabular-nums text-gray-900">{value}</dd></div>
        ))}
      </dl>
      <div className="mt-auto border-t border-gray-100 pt-3"><HealthAddress projectId={projectId} part={part} canManage={canManage} onSaved={onSaved} /></div>
    </section>
  );
}
