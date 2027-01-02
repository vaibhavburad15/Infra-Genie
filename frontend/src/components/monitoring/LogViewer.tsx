/** Recent log lines of a deployed app, newest first. */
import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { Loader2, RefreshCw, ScrollText, Search } from 'lucide-react';
import { getMonitorLogs, type MonitorLogLine } from '@/api';
import { EmptyState, ErrorBanner, LoadingState } from '@/components/ui';
import { dateTime } from './format';

interface Loaded { lines: MonitorLogLine[]; nextBefore: number | null; searchedTo: number | null; reason: string | null }

export default function LogViewer({ projectId }: { projectId: string }) {
  const [typed, setTyped] = useState('');
  const [query, setQuery] = useState('');
  const [errorsOnly, setErrorsOnly] = useState(false);
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [busy, setBusy] = useState<'new' | 'older' | null>('new');
  const [error, setError] = useState('');
  const turn = useRef(0);

  const load = useCallback(async (before: number | null) => {
    const mine = ++turn.current;
    setBusy(before === null ? 'new' : 'older');
    setError('');
    try {
      const page = await getMonitorLogs(projectId, { q: query, errors: errorsOnly, before });
      if (mine !== turn.current) return;
      setLoaded((old) => {
        const kept = before === null ? [] : old?.lines ?? [];
        const ids = new Set(kept.map((l) => l.id));
        return {
          lines: [...kept, ...page.lines.filter((l) => !ids.has(l.id))],
          nextBefore: page.next_before, searchedTo: page.searched_to, reason: page.reason,
        };
      });
    } catch (e) {
      if (mine === turn.current) setError(e instanceof Error ? e.message : 'The logs could not be loaded.');
    } finally {
      if (mine === turn.current) setBusy(null);
    }
  }, [projectId, query, errorsOnly]);
  useEffect(() => {
    void load(null);
    return () => { turn.current++; };
  }, [load]);

  const search = (e: FormEvent) => {
    e.preventDefault();
    if (typed.trim() === query) void load(null); else setQuery(typed.trim());
  };
  if (loaded?.reason) return <div className="card"><EmptyState icon={ScrollText} title="No logs for this app" description={loaded.reason} /></div>;

  return (
    <div className="space-y-3">
      <form onSubmit={search} className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-0 flex-1 basis-56">
          <Search size={15} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-gray-400" />
          <input className="input pl-9!" type="search" value={typed} onChange={(e) => setTyped(e.target.value)} placeholder="Search the logs" aria-label="Search the logs" maxLength={200} />
        </div>
        <label className="flex h-9 cursor-pointer items-center gap-2 px-1 text-sm text-gray-700">
          <input type="checkbox" className="h-4 w-4 accent-(--color-primary)" checked={errorsOnly} onChange={(e) => setErrorsOnly(e.target.checked)} /> Errors only
        </label>
        <button type="submit" className="btn btn-secondary">Search</button>
        <button type="button" onClick={() => void load(null)} disabled={busy !== null} className="btn btn-secondary btn-icon" aria-label="Load the newest lines" title="Load the newest lines">
          <RefreshCw size={15} className={busy === 'new' ? 'animate-spin' : ''} />
        </button>
      </form>
      {error && <ErrorBanner message={error} />}
      {!loaded ? (busy && <div className="card"><LoadingState label="Reading logs from AWS…" /></div>) : (
        <div className={`card overflow-hidden transition-opacity ${busy === 'new' ? 'opacity-60' : ''}`}>
          {loaded.lines.length === 0 ? (
            <EmptyState icon={ScrollText} title={query || errorsOnly ? 'No matching lines' : 'No log lines'}
              description={loaded.searchedTo ? `Searched back to ${dateTime(loaded.searchedTo)}.` : undefined} />
          ) : (
            <ol className="max-h-[65vh] overflow-auto py-1 font-mono text-xs leading-5" tabIndex={0} aria-label="Log lines, newest first">
              {loaded.lines.map((l) => (
                <li key={l.id} className={`flex flex-col gap-x-4 border-l-2 px-4 py-0.5 sm:flex-row ${l.is_error ? 'border-red-500 bg-danger-bg' : 'border-transparent hover:bg-gray-50'}`}>
                  <time className="shrink-0 tabular-nums text-gray-500" dateTime={new Date(l.at).toISOString()}>
                    {new Date(l.at).toLocaleString(undefined, { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', second: '2-digit' })}
                  </time>
                  <span className={`min-w-0 whitespace-pre-wrap break-words ${l.is_error ? 'text-danger' : 'text-gray-800'}`}>{l.message}</span>
                </li>
              ))}
            </ol>
          )}
          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-gray-200 px-4 py-2.5 text-xs text-gray-500">
            <span>{loaded.lines.length} {loaded.lines.length === 1 ? 'line' : 'lines'}, newest first</span>
            {loaded.nextBefore !== null ? (
              <button type="button" onClick={() => void load(loaded.nextBefore)} disabled={busy !== null} className="btn btn-secondary btn-sm">
                {busy === 'older' && <Loader2 size={13} className="animate-spin" />} Look further back
              </button>
            ) : <span>That is everything from the last 7 days.</span>}
          </div>
        </div>
      )}
    </div>
  );
}
