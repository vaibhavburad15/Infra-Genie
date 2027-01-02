/** Log lines of a deployed app in a terminal window: newest at the bottom, search, errors, live updates. */
import { Fragment, useCallback, useEffect, useLayoutEffect, useRef, useState, type FormEvent } from 'react';
import { ArrowDown, Check, Copy, Maximize2, Minimize2, ScrollText, WrapText } from 'lucide-react';
import { getMonitorLogs, type MonitorLogLine } from '@/api';
import { EmptyState } from '@/components/ui';
import { dateTime } from './format';
import type { TabReload } from './ProjectMonitor';
import { LogText, plain } from './terminal';

interface Loaded { lines: MonitorLogLine[]; nextBefore: number | null; searchedTo: number | null; reason: string | null }
const LIVE_SECONDS = 10;
/** Close enough to the end to keep following it. */
const NEAR_END = 40;

const clock = (at: number) => {
  const d = new Date(at);
  return `${d.toLocaleTimeString('en-GB', { hour12: false })}.${String(d.getMilliseconds()).padStart(3, '0')}`;
};
const day = (at: number) => new Date(at).toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' });

function pretty(message: string): string {
  if (!/^\s*[{[]/.test(message)) return message;
  try { return JSON.stringify(JSON.parse(message), null, 2); } catch { return message; }
}

function CopyText({ text, label }: { text: () => string; label: string }) {
  const [state, setState] = useState<'' | 'done' | 'failed'>('');
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);
  const copy = async () => {
    try { await navigator.clipboard.writeText(text()); setState('done'); } catch { setState('failed'); }
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setState(''), 2000);
  };
  return <button type="button" onClick={() => void copy()} className={TOOL}>{state === 'done' ? <Check size={13} /> : <Copy size={13} />}<span>{state === 'done' ? 'Copied' : state === 'failed' ? 'Copy failed' : label}</span></button>;
}

const TOOL = 'inline-flex h-7 items-center gap-1.5 rounded-md px-2 font-sans text-xs text-[#8b949e] transition-colors hover:bg-white/10 hover:text-[#f0f6fc] focus-visible:outline-2 focus-visible:outline-[#79c0ff]';
const TOOL_ON = 'bg-white/10 text-[#f0f6fc]!';

function Line({ line, query, wrap, open, onToggle }: { line: MonitorLogLine; query: string; wrap: boolean; open: boolean; onToggle: () => void }) {
  const rows = line.message.split('\n');
  // Selecting text to copy it must not open the line.
  const click = () => { if (!window.getSelection()?.toString()) onToggle(); };
  return (
    <li className={`border-l-2 pl-3 pr-4 ${line.is_error ? 'border-[#f85149] bg-[#f85149]/10' : 'border-transparent'} ${open ? 'bg-white/5' : 'hover:bg-white/5'}`}>
      <div onClick={click} className="flex cursor-pointer flex-col gap-x-3 sm:flex-row">
        <button type="button" onClick={(e) => { e.stopPropagation(); onToggle(); }} aria-expanded={open} title={new Date(line.at).toLocaleString()}
          className="shrink-0 self-start tabular-nums text-[#8b949e] focus-visible:outline-2 focus-visible:outline-[#79c0ff]">{clock(line.at)}</button>
        <span className={`min-w-0 flex-1 ${wrap ? 'whitespace-pre-wrap break-words' : 'truncate'} ${line.is_error ? 'text-[#ffa198]' : 'text-[#e6edf3]'}`}>
          {line.is_error && <span className="sr-only">Error: </span>}
          <LogText text={wrap ? line.message : rows[0]} query={query} error={line.is_error} />
          {!wrap && rows.length > 1 && <span className="ml-2 text-[#8b949e]">[+{rows.length - 1} {rows.length === 2 ? 'line' : 'lines'}]</span>}
        </span>
      </div>
      {open && (
        <div className="my-1.5 rounded-md border border-[#30363d] bg-[#010409] p-3">
          <div className="mb-1.5 flex items-center justify-between gap-3 font-sans text-xs text-[#8b949e]">
            <span>{new Date(line.at).toLocaleString(undefined, { dateStyle: 'full', timeStyle: 'long' })}</span><CopyText text={() => plain(line.message)} label="Copy" />
          </div>
          <pre className="max-h-80 overflow-auto whitespace-pre-wrap break-words text-[#e6edf3]"><LogText text={pretty(line.message)} query={query} error={line.is_error} /></pre>
        </div>
      )}
    </li>
  );
}

export default function LogViewer({ projectId, tabReload, live, until, onUntil }: {
  projectId: string; tabReload: TabReload; live: boolean;
  /** Show lines up to this moment (ms) instead of the newest. */
  until: number | null; onUntil: (until: number | null) => void;
}) {
  const [typed, setTyped] = useState('');
  const [query, setQuery] = useState('');
  const [errorsOnly, setErrorsOnly] = useState(false);
  const [wrap, setWrap] = useState(false);
  const [open, setOpen] = useState<ReadonlySet<string>>(new Set());
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [busy, setBusy] = useState<'new' | 'older' | 'live' | null>('new');
  const [error, setError] = useState('');
  const turn = useRef(0);
  const working = useRef(false);
  const box = useRef<HTMLDivElement>(null);
  const screen = useRef<HTMLDivElement>(null);
  const atEnd = useRef(true);
  const shown = useRef<{ first?: string; last?: string; height: number }>({ height: 0 });
  const [unseen, setUnseen] = useState(0);
  const [full, setFull] = useState(false);

  const load = useCallback(async (kind: 'new' | 'older' | 'live', before: number | null) => {
    const mine = ++turn.current;
    working.current = true;
    setBusy(kind);
    setError('');
    try {
      const page = await getMonitorLogs(projectId, { q: query, errors: errorsOnly, before });
      if (mine !== turn.current) return;
      shown.current.height = screen.current?.scrollHeight ?? 0; // opened lines change it after the last load
      setLoaded((old) => {
        const fresh: Loaded = { lines: page.lines, nextBefore: page.next_before, searchedTo: page.searched_to, reason: page.reason };
        if (!old || kind === 'new') return fresh;
        const ids = new Set(old.lines.map((l) => l.id));
        const added = page.lines.filter((l) => !ids.has(l.id));
        if (kind === 'older') return { ...fresh, lines: [...old.lines, ...added] };
        // Nothing in common with what is shown: lines in between would be missing, so start over.
        if (old.lines.length && page.lines.length && added.length === page.lines.length) return fresh;
        return added.length ? { ...old, lines: [...added, ...old.lines] } : old;
      });
    } catch (e) {
      if (mine === turn.current) setError(e instanceof Error ? e.message : 'The logs could not be loaded.');
    } finally {
      if (mine === turn.current) { working.current = false; setBusy(null); }
    }
  }, [projectId, query, errorsOnly]);
  useEffect(() => {
    void load('new', until);
    tabReload.current = () => load('new', until);
    return () => { turn.current++; tabReload.current = null; };
  }, [load, until, tabReload]);

  // A search can read days of logs, so only the plain newest lines follow along.
  const following = live && until === null && !query && !errorsOnly;
  useEffect(() => {
    if (!following) return;
    const timer = setInterval(() => { if (!document.hidden && !working.current) void load('live', null); }, LIVE_SECONDS * 1000);
    return () => clearInterval(timer);
  }, [following, load]);

  // Stay at the newest line, or keep the line being read in place when older ones are added above it.
  const lines = loaded?.lines;
  useLayoutEffect(() => {
    const el = screen.current;
    if (!el || !lines) return;
    const first = lines[lines.length - 1]?.id, last = lines[0]?.id, old = shown.current;
    const same = old.last !== undefined && lines.some((l) => l.id === old.last);
    if (!same || atEnd.current) { el.scrollTop = el.scrollHeight; atEnd.current = true; setUnseen(0); }
    else if (first !== old.first) el.scrollTop += el.scrollHeight - old.height;
    else if (last !== old.last) setUnseen((n) => n + lines.findIndex((l) => l.id === old.last));
    shown.current = { first, last, height: el.scrollHeight };
  }, [lines]);
  const onScroll = () => {
    const el = screen.current!;
    atEnd.current = el.scrollHeight - el.scrollTop - el.clientHeight < NEAR_END;
    if (atEnd.current) setUnseen(0);
  };
  const toEnd = () => { const el = screen.current; if (el) el.scrollTop = el.scrollHeight; };
  useEffect(() => {
    const change = () => setFull(!!box.current && document.fullscreenElement === box.current);
    document.addEventListener('fullscreenchange', change);
    return () => document.removeEventListener('fullscreenchange', change);
  }, []);
  const toggleFull = () => void (full ? document.exitFullscreen() : box.current?.requestFullscreen())?.catch(() => undefined);

  const search = (e: FormEvent) => {
    e.preventDefault();
    if (typed.trim() === query) void load('new', until); else setQuery(typed.trim());
  };
  const toggle = (id: string) => setOpen((old) => { const next = new Set(old); if (!next.delete(id)) next.add(id); return next; });
  if (loaded?.reason) return <div className="card"><EmptyState icon={ScrollText} title="No logs for this app" description={loaded.reason} /></div>;
  const errors = lines?.filter((l) => l.is_error).length ?? 0;
  const ordered = lines ? [...lines].reverse() : [];

  return (
    <div ref={box} className="flex flex-col overflow-hidden rounded-xl border border-[#30363d] bg-[#0d1117] text-[#e6edf3] shadow-(--shadow-pop) scheme-dark">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-[#30363d] bg-[#161b22] px-3.5 py-1.5">
        <span className="flex gap-1.5" aria-hidden><i className="h-3 w-3 rounded-full bg-[#ff5f57]" /><i className="h-3 w-3 rounded-full bg-[#febc2e]" /><i className="h-3 w-3 rounded-full bg-[#28c840]" /></span>
        <span className="inline-flex items-center gap-2 font-mono text-xs text-[#8b949e]">
          <span className={`h-1.5 w-1.5 rounded-full ${following ? 'bg-[#3fb950] motion-safe:animate-pulse' : 'bg-[#8b949e]'}`} />{following ? 'live' : until !== null ? 'past lines' : query || errorsOnly ? 'filtered' : 'paused'}
        </span>
        <span className="flex-1" />
        <div className="flex flex-wrap items-center gap-1">
          <button type="button" aria-pressed={errorsOnly} onClick={() => setErrorsOnly(!errorsOnly)} className={`${TOOL} ${errorsOnly ? TOOL_ON : ''}`}><span className="h-2 w-2 rounded-full bg-[#f85149]" />Errors only</button>
          <button type="button" aria-pressed={wrap} onClick={() => setWrap(!wrap)} className={`${TOOL} ${wrap ? TOOL_ON : ''}`} aria-label="Wrap long lines" title="Wrap long lines"><WrapText size={14} /></button>
          {ordered.length > 0 && <CopyText text={() => ordered.map((l) => `${new Date(l.at).toISOString()} ${plain(l.message)}`).join('\n')} label="Copy all" />}
          {document.fullscreenEnabled && <button type="button" onClick={toggleFull} className={TOOL} aria-label={full ? 'Leave full screen' : 'Full screen'} title={full ? 'Leave full screen' : 'Full screen'}>{full ? <Minimize2 size={14} /> : <Maximize2 size={14} />}</button>}
        </div>
      </div>

      <div className="relative min-h-0 flex-1">
        <div ref={screen} onScroll={onScroll} tabIndex={0} role="region" aria-label="Log lines, newest at the bottom" aria-busy={busy === 'new'}
          className={`overflow-auto py-2 [overflow-anchor:none] font-mono text-[12.5px] leading-[1.65] transition-opacity focus-visible:outline-none ${full ? 'h-full' : 'h-[62vh] min-h-80'} ${busy === 'new' && loaded ? 'opacity-50' : ''}`}>
          {!loaded ? busy && <p className="px-4 text-[#8b949e]" role="status">Reading logs from AWS…</p> : (
            <>
              <p className="px-4 text-[#8b949e]">
                {loaded.nextBefore !== null
                  ? <button type="button" onClick={() => void load('older', loaded.nextBefore)} disabled={busy === 'new' || busy === 'older'} className="text-[#79c0ff] hover:underline disabled:text-[#8b949e] disabled:no-underline">{busy === 'older' ? 'Loading older lines…' : '↑ Load older lines'}</button>
                  : 'That is everything from the last 7 days.'}
              </p>
              {ordered.length === 0 && <p className="px-4 text-[#e3b341]">{query || errorsOnly ? 'No matching lines.' : 'No log lines.'}{loaded.searchedTo ? ` Searched back to ${dateTime(loaded.searchedTo)}.` : ''}</p>}
              <ol>
                {ordered.map((l, i) => (
                  <Fragment key={l.id}>
                    {(i === 0 || day(l.at) !== day(ordered[i - 1].at)) && <li className="px-4 py-1 text-[#8b949e]" data-day>── {day(l.at)} ──</li>}
                    <Line line={l} query={query} wrap={wrap} open={open.has(l.id)} onToggle={() => toggle(l.id)} />
                  </Fragment>
                ))}
              </ol>
              {following && <p className="px-4 text-[#8b949e]" aria-hidden><span className="inline-block h-[1.1em] w-[0.6em] translate-y-[0.2em] bg-[#e6edf3] motion-safe:animate-[terminal-blink_1.1s_steps(1)_infinite]" /></p>}
            </>
          )}
          {error && <p className="px-4 text-[#ff7b72]" role="alert">{error} <button type="button" onClick={() => void load('new', until)} className="text-[#79c0ff] hover:underline">Try again</button></p>}
        </div>
        {unseen > 0 && (
          <button type="button" onClick={toEnd} className="absolute bottom-3 left-1/2 inline-flex -translate-x-1/2 items-center gap-1.5 rounded-full bg-[#1f6feb] px-3 py-1 text-xs font-medium text-white shadow-lg hover:bg-[#388bfd]">
            <ArrowDown size={13} /> {unseen} new {unseen === 1 ? 'line' : 'lines'}
          </button>
        )}
      </div>

      {until !== null && (
        <p className="border-t border-[#30363d] px-4 py-1.5 font-mono text-xs text-[#e3b341]">
          Lines up to {dateTime(until)}. <button type="button" onClick={() => onUntil(null)} className="text-[#79c0ff] hover:underline">Back to newest</button>
        </p>
      )}
      <form onSubmit={search} className="flex flex-wrap items-center gap-x-2.5 gap-y-1 border-t border-[#30363d] bg-[#161b22] px-4 py-2 font-mono text-[12.5px]">
        <label htmlFor="log-search" className="shrink-0"><span className="text-[#7ee787]" aria-hidden>$</span> <span className="text-[#d2a8ff]">search</span></label>
        <input id="log-search" type="search" value={typed} onChange={(e) => { setTyped(e.target.value); if (!e.target.value) setQuery(''); }} placeholder="type a word, then press Enter" maxLength={200} autoComplete="off" spellCheck={false}
          className="h-7 min-w-0 flex-1 basis-40 bg-transparent text-[#f0f6fc] caret-[#7ee787] outline-none placeholder:text-[#8b949e]" />
        <span className="shrink-0 text-xs tabular-nums text-[#8b949e]">
          {lines && <>{lines.length} {lines.length === 1 ? 'line' : 'lines'}{errors > 0 && <>, <span className="text-[#ff7b72]">{errors} with errors</span></>}{following ? `, updates every ${LIVE_SECONDS} s` : ', not following new lines'}</>}
        </span>
      </form>
    </div>
  );
}
