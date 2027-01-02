/** Colours for log text, as a terminal shows it. The log window is dark in both themes. */
import type { ReactNode } from 'react';

const C = { red: '#ff7b72', green: '#7ee787', yellow: '#e3b341', blue: '#79c0ff', magenta: '#d2a8ff', cyan: '#76e3ea', gray: '#8b949e', white: '#f0f6fc' };
const ANSI: Record<number, string> = { 30: C.gray, 31: C.red, 32: C.green, 33: C.yellow, 34: C.blue, 35: C.magenta, 36: C.cyan, 37: C.white, 90: C.gray, 91: C.red, 92: C.green, 93: C.yellow, 94: C.blue, 95: C.magenta, 96: C.cyan, 97: C.white };
// eslint-disable-next-line no-control-regex
const ESCAPES = /\x1b\[[\d;?]*[A-Za-z]/g, ESCAPE = /\x1b\[([\d;]*)m/g;

/** The message without the invisible colour codes some apps write. */
export const plain = (text: string) => text.replace(ESCAPES, '');

const WORDS: [RegExp, string][] = [
  [/\b(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\b(?= \/)/, C.magenta],
  [/\b(?:ERROR|ERR|FATAL|CRITICAL|FAILED|Exception|\w*Error)\b/, C.red],
  [/\b(?:WARN|WARNING|warning|deprecated|disconnected)\b/, C.yellow],
  [/\b(?:INFO|SUCCESS|OK|connected|started|listening|ready)\b/, C.green],
  [/\bhttps?:\/\/[^\s"')]+/, C.blue],
  [/"[^"\n]{1,200}"/, C.cyan],
  [/\b(?:[0-9a-f]{24}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b/, C.blue],
  [/(?<![\w.-])\d+(?:\.\d+)?(?:ms|s|%|MB|KB|GB)?(?![\w.-])/, C.blue],
];
const ANY = new RegExp(WORDS.map(([r]) => `(${r.source})`).join('|'), 'g');

/** An HTTP answer code reads by its result: green for fine, red for a server error. */
const httpColor = (word: string, before: string) =>
  /^[1-5]\d\d$/.test(word) && /(?:\/\S*"?|HTTP\/[\d.]+"?|status(?: code)?:?) $/i.test(before) ? (word >= '500' ? C.red : word >= '400' ? C.yellow : C.green) : null;

function paint(text: string): ReactNode[] {
  const out: ReactNode[] = [];
  let from = 0;
  for (const m of text.matchAll(ANY)) {
    const color = httpColor(m[0], text.slice(0, m.index)) ?? WORDS[m.slice(1).findIndex((g) => g !== undefined)][1];
    out.push(text.slice(from, m.index), <span key={m.index} style={{ color }}>{m[0]}</span>);
    from = m.index + m[0].length;
  }
  return [...out, text.slice(from)];
}

function mark(text: string, query: string): ReactNode[] {
  const out: ReactNode[] = [], low = text.toLowerCase(), needle = query.toLowerCase();
  let from = 0;
  for (let at = low.indexOf(needle); at >= 0; at = low.indexOf(needle, from)) {
    out.push(text.slice(from, at), <mark key={at} className="rounded-xs bg-[#e3b341] text-[#0d1117]">{text.slice(at, at + needle.length)}</mark>);
    from = at + needle.length;
  }
  return [...out, text.slice(from)];
}

/** Found words when searching, else the app's own colours, else colours by meaning. */
export function LogText({ text, query, error }: { text: string; query: string; error: boolean }): ReactNode {
  if (query) return mark(plain(text), query);
  if (text.search(ESCAPE) < 0) return error ? plain(text) : paint(plain(text));
  const out: ReactNode[] = [];
  let from = 0, color: string | undefined, bold = false;
  const push = (to: number) => { if (to > from) out.push(<span key={from} style={{ color, fontWeight: bold ? 600 : undefined }}>{plain(text.slice(from, to))}</span>); };
  for (const m of text.matchAll(ESCAPE)) {
    push(m.index);
    from = m.index + m[0].length;
    const codes = m[1].split(';').map(Number);
    for (let i = 0; i < codes.length; i++) {
      const code = codes[i];
      if (code === 38 || code === 48) { i += codes[i + 1] === 2 ? 4 : 2; continue; } // extended colours are not shown
      if (code === 0) { color = undefined; bold = false; } else if (code === 1) bold = true; else if (code === 22) bold = false; else if (code === 39) color = undefined; else color = ANSI[code] ?? color;
    }
  }
  push(text.length);
  return out;
}
