/** Building blocks shared by every section of the project details drawer. */
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { Check, ChevronRight, Copy, Info, AlertTriangle, type LucideIcon } from 'lucide-react';
import { humanize, isObject, type Json, type NamedFile } from './parse';

export function CopyButton({ text, label = 'Copy' }: { text: string; label?: string }) {
  const [state, setState] = useState<'idle' | 'copied' | 'failed'>('idle');
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setState('copied');
    } catch {
      setState('failed');
    }
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setState('idle'), 2000);
  };
  return (
    <button type="button" onClick={copy} className="btn btn-secondary btn-sm" aria-live="polite">
      {state === 'copied' ? <Check size={13} /> : <Copy size={13} />}
      {state === 'copied' ? 'Copied' : state === 'failed' ? 'Copy failed' : label}
    </button>
  );
}

export function Note({ tone = 'info', children }: { tone?: 'info' | 'warning'; children: ReactNode }) {
  const Icon = tone === 'warning' ? AlertTriangle : Info;
  return (
    <div className={`flex items-start gap-2.5 rounded-[10px] px-3.5 py-3 text-[13px] leading-5 text-gray-700 ${tone === 'warning' ? 'bg-warning-bg' : 'bg-info-bg'}`}>
      <Icon size={16} className={`mt-0.5 shrink-0 ${tone === 'warning' ? 'text-warning' : 'text-info'}`} />
      <div className="min-w-0 break-words">{children}</div>
    </div>
  );
}

export function Block({ title, hint, children }: { title: string; hint?: string; children: ReactNode }) {
  return (
    <section>
      <h4 className="flex items-center gap-2.5 text-base font-semibold leading-6 text-(--tone)">
        <span className="h-4 w-1 shrink-0 rounded-full bg-(--tone-fill)" aria-hidden />
        {title}
      </h4>
      {hint && <p className="mt-0.5 pl-3.5 text-[13px] leading-5 text-gray-500">{hint}</p>}
      <div className="mt-3">{children}</div>
    </section>
  );
}

/** Label/value pairs; empty values are left out. */
export function Facts({ items }: { items: [label: string, value: ReactNode][] }) {
  const shown = items.filter(([, v]) => v !== undefined && v !== null && v !== '');
  if (!shown.length) return null;
  return (
    <dl className="grid grid-cols-2 gap-x-6 gap-y-3 sm:grid-cols-3">
      {shown.map(([label, value]) => (
        <div key={label} className="min-w-0">
          <dt className="text-xs text-gray-500">{label}</dt>
          <dd className="mt-0.5 break-words text-sm font-medium text-gray-800">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

export function IconTile({ icon: Icon }: { icon: LucideIcon }) {
  return (
    <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-(--tone-bg) text-(--tone)">
      <Icon size={17} strokeWidth={1.9} />
    </span>
  );
}

export function Disclosure({ title, children, open = false }: { title: ReactNode; children: ReactNode; open?: boolean }) {
  return (
    <details open={open} className="group">
      <summary className="flex cursor-pointer list-none items-center gap-1.5 rounded text-[13px] font-medium text-(--tone) [&::-webkit-details-marker]:hidden">
        <ChevronRight size={14} className="shrink-0 transition-transform group-open:rotate-90" />
        {title}
      </summary>
      <div className="mt-2">{children}</div>
    </details>
  );
}

// ── Code ─────────────────────────────────────────────────────────────────────

export function CodeBlock({ content }: { content: string }) {
  const lines = content.replace(/\s+$/, '').split(/\r?\n/);
  return (
    <div className="max-h-[520px] overflow-auto bg-gray-50 py-3 font-mono text-xs leading-5" tabIndex={0} role="region" aria-label="File contents">
      <table className="border-collapse">
        <tbody>
          {lines.map((line, i) => (
            <tr key={i}>
              <td className="w-12 min-w-12 select-none pr-4 text-right align-top text-gray-400" aria-hidden>{i + 1}</td>
              <td className={`whitespace-pre pr-4 ${/^\s*(#|\/\/)/.test(line) ? 'text-gray-500' : 'text-gray-800'}`}>{line || ' '}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** One or more files with a picker, line numbers, and copy. */
export function FileViewer({ files }: { files: NamedFile[] }) {
  const [selected, setSelected] = useState(0);
  const file = files[selected] ?? files[0];
  if (!file) return null;
  return (
    <div className="card overflow-hidden">
      <div className="flex items-center justify-between gap-3 border-b border-gray-200 px-3 py-2">
        <div className="flex min-w-0 flex-wrap gap-1">
          {files.map((f, i) => (
            <button
              key={`${f.name}-${i}`}
              type="button"
              aria-pressed={f === file}
              onClick={() => setSelected(i)}
              className={`rounded-md px-2.5 py-1 font-mono text-xs transition-colors ${f === file ? 'bg-(--tone-bg) font-medium text-(--tone)' : 'text-gray-600 hover:bg-gray-100'}`}
            >
              {f.name}
            </button>
          ))}
        </div>
        <CopyButton text={file.content} />
      </div>
      <CodeBlock content={file.content} />
    </div>
  );
}

// ── Markdown (the small subset the agents write) ─────────────────────────────

function inline(text: string): ReactNode[] {
  return text.split(/(`[^`]+`|\*\*[^*]+\*\*)/).map((part, i) => {
    if (/^`[^`]+`$/.test(part)) return <code key={i} className="rounded bg-gray-100 px-1 py-0.5 font-mono text-[0.9em]">{part.slice(1, -1)}</code>;
    if (/^\*\*[^*]+\*\*$/.test(part)) return <strong key={i} className="font-semibold text-gray-800">{part.slice(2, -2)}</strong>;
    return part;
  });
}

export const RichText = ({ text }: { text: string }) => <>{inline(text)}</>;

export function BulletList({ items }: { items: ReactNode[] }) {
  return (
    <ul className="space-y-2">
      {items.map((item, i) => (
        <li key={i} className="flex items-start gap-2.5 text-sm leading-6 text-gray-700">
          <span className="mt-[9px] h-1.5 w-1.5 shrink-0 rounded-full bg-gray-400" aria-hidden />
          <span className="min-w-0 break-words">{item}</span>
        </li>
      ))}
    </ul>
  );
}

export function Markdown({ text }: { text: string }) {
  const lines = text.split(/\r?\n/);
  const out: ReactNode[] = [];
  const cells = (l: string) => l.trim().replace(/^\||\|$/g, '').split('|').map((c) => c.trim());
  const isItem = (l: string) => /^\s*(?:[-*+]|\d+[.)])\s+/.test(l);
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim() || /^\s*([-*_])\1{2,}\s*$/.test(line)) { i++; continue; }

    const fence = line.match(/^\s*```\s*([\w.-]*)/);
    if (fence) {
      const body: string[] = [];
      i++;
      while (i < lines.length && !/^\s*```/.test(lines[i])) body.push(lines[i++]);
      i++;
      out.push(<FileViewer key={out.length} files={[{ name: fence[1] || 'text', content: body.join('\n') }]} />);
      continue;
    }
    const heading = line.match(/^#{1,6}\s+(.*?)\s*#*$/) ?? line.match(/^\s*\*\*([^*]+)\*\*:?\s*$/);
    if (heading) {
      out.push(<h4 key={out.length} className="pt-1 text-base font-semibold leading-6 text-(--tone)">{inline(heading[1].replace(/^\*\*|\*\*$/g, ''))}</h4>);
      i++;
      continue;
    }
    if (line.includes('|') && /^[\s|:-]*-[\s|:-]*$/.test(lines[i + 1] ?? '') && lines[i + 1].includes('|')) {
      const head = cells(line);
      const rows: string[][] = [];
      i += 2;
      while (i < lines.length && lines[i].includes('|')) rows.push(cells(lines[i++]));
      out.push(
        <div key={out.length} className="card overflow-x-auto">
          <table className="w-full text-sm">
            <thead><tr className="border-b border-gray-200">{head.map((h, k) => <th key={k} className="px-4 py-2.5 text-left text-xs font-medium text-gray-500">{inline(h)}</th>)}</tr></thead>
            <tbody>
              {rows.map((r, k) => (
                <tr key={k} className="border-b border-gray-100 last:border-0">
                  {r.map((c, n) => <td key={n} className="px-4 py-2.5 align-top text-gray-700">{inline(c)}</td>)}
                </tr>
              ))}
            </tbody>
          </table>
        </div>,
      );
      continue;
    }
    if (isItem(line)) {
      const items: string[] = [];
      while (i < lines.length && lines[i].trim() && !/^\s*```/.test(lines[i])) {
        // Checkbox marks are the AI's formatting, not a record of finished work.
        if (isItem(lines[i])) items.push(lines[i].replace(/^\s*(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s*)?/, ''));
        else if (/^\s/.test(lines[i])) items[items.length - 1] += ` ${lines[i].trim()}`;
        else break;
        i++;
      }
      out.push(<BulletList key={out.length} items={items.map((t, k) => <RichText key={k} text={t} />)} />);
      continue;
    }
    const para: string[] = [line.trim()];
    i++;
    while (i < lines.length && lines[i].trim() && !isItem(lines[i]) && !/^\s*(```|#{1,6}\s|\|)/.test(lines[i])) para.push(lines[i++].trim());
    out.push(<p key={out.length} className="text-sm leading-6 text-gray-700">{inline(para.join(' '))}</p>);
  }
  return <div className="space-y-3">{out}</div>;
}

// ── Any other structured value ───────────────────────────────────────────────

/** Readable rendering for JSON whose exact shape is not known in advance. */
export function StructuredValue({ value }: { value: Json }): ReactNode {
  if (value === null || value === '') return <span className="text-sm text-gray-500">Not specified</span>;
  if (typeof value === 'boolean') return <span className="text-sm text-gray-700">{value ? 'Yes' : 'No'}</span>;
  if (typeof value !== 'object') {
    const text = String(value);
    return text.includes('\n') ? <Markdown text={text} /> : <span className="text-sm leading-6 text-gray-700"><RichText text={text} /></span>;
  }
  if (Array.isArray(value)) {
    if (!value.length) return <span className="text-sm text-gray-500">None</span>;
    if (value.every((v) => v === null || typeof v !== 'object')) {
      return <BulletList items={value.map((v, i) => <RichText key={i} text={String(v)} />)} />;
    }
    return (
      <div className="space-y-3">
        {value.map((v, i) => <div key={i} className="rounded-lg border border-gray-200 p-3"><StructuredValue value={v} /></div>)}
      </div>
    );
  }
  if (!isObject(value)) return null;
  return (
    <dl className="space-y-2.5">
      {Object.entries(value).map(([k, v]) => (
        <div key={k} className="min-w-0">
          <dt className="text-xs font-medium text-gray-500">{humanize(k)}</dt>
          <dd className={`mt-0.5 min-w-0 break-words ${isObject(v) ? 'border-l-2 border-gray-200 pl-3' : ''}`}><StructuredValue value={v} /></dd>
        </div>
      ))}
    </dl>
  );
}
