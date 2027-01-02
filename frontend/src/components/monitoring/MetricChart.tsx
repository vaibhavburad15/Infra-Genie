/** One chart panel: axis, time cursor, drag to zoom, outage and deployment marks. */
import { memo, useContext, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent, type PointerEvent } from 'react';
import { Info, Maximize2 } from 'lucide-react';
import type { MonitorChart } from '@/api';
import { CursorContext, useCursor } from './cursor';
import { metric } from './format';
import { axisLabel, sum, tickLabel, timeTicks, valueTicks, values } from './scale';

type Series = MonitorChart['series'][number];
/** Things that happened, drawn on every chart (unix seconds). */
export interface Marks { deployedAt: number | null; outages: { from: number; to: number; label: string }[] }

const PART_NAME: Record<string, string> = { frontend: 'Frontend', backend: 'Backend', database: 'Database' };
export const seriesName = (s: Series) => s.label ?? PART_NAME[s.part] ?? s.part;
/** Errors are always red; everything else has the colour of its part of the app. */
export const seriesColor = (chart: MonitorChart, s: Series) =>
  (chart.id === 'errors' || chart.id === 'frontend_errors' ? 'var(--viz-error)' : `var(--viz-${s.part})`);
const TOP = 10, BOTTOM = 22, RIGHT = 10;

const clock = (t: number, withDay: boolean) => new Date(t * 1000).toLocaleString(undefined, {
  ...(withDay ? { day: 'numeric', month: 'short' } as const : {}), hour: '2-digit', minute: '2-digit', hour12: false,
});

/** The number at the top right: the latest (or total), or the one under the cursor. */
function Headline({ chart }: { chart: MonitorChart }) {
  const cursor = useCursor(chart.id);
  const bars = chart.kind === 'bar';
  const points = chart.series[0].points;
  const all = values(points);
  const at = cursor && points.find(([t]) => t === cursor.time);
  const value = at ? at[1] : bars ? sum(all) : all[all.length - 1] ?? null;
  return (
    <p className="shrink-0 text-right leading-6">
      <span className="text-lg font-semibold tabular-nums tracking-tight text-gray-900">{value === null ? '—' : metric(value, chart.unit)}</span>
      <span className="ml-1.5 text-[11px] text-gray-500">{at ? clock(at[0], false) : bars ? 'total' : 'latest'}</span>
    </p>
  );
}

function Legend({ chart }: { chart: MonitorChart }) {
  const cursor = useCursor(chart.id);
  return (
    <ul className="flex flex-wrap gap-x-4 gap-y-1">
      {chart.series.map((s) => {
        const all = values(s.points);
        const at = cursor && s.points.find(([t]) => t === cursor.time);
        const value = at ? at[1] : all[all.length - 1] ?? null;
        return (
          <li key={s.part} className="flex items-center gap-1.5 text-xs text-gray-600">
            <span className="h-0.5 w-3.5 rounded-full" style={{ background: seriesColor(chart, s) }} aria-hidden />
            {seriesName(s)} <b className="font-semibold tabular-nums text-gray-900">{value === null ? '—' : metric(value, chart.unit)}</b>
          </li>
        );
      })}
    </ul>
  );
}

interface Geometry { width: number; height: number; left: number; plotW: number; plotH: number; max: number; period: number; x: (t: number) => number; y: (v: number) => number }

/** Line, dots and readout at the time under the pointer. Redrawn on every move, unlike the chart below it. */
function CursorLayer({ chart, g, marks }: { chart: MonitorChart; g: Geometry; marks: Marks }) {
  const cursor = useCursor(chart.id);
  const points = chart.series[0].points;
  const i = cursor ? points.findIndex(([t]) => t === cursor.time) : -1;
  if (!cursor || i < 0) return null;
  const t = points[i][0], cx = g.x(t + g.period / 2);
  const bars = chart.kind === 'bar';
  const outage = marks.outages.find((o) => o.from < t + g.period && o.to > t);
  const withDay = points[points.length - 1][0] - points[0][0] > 20 * 3600;
  return (
    <>
      <svg width={g.width} height={g.height} className="pointer-events-none absolute inset-0" aria-hidden>
        <line x1={cx} x2={cx} y1={TOP} y2={TOP + g.plotH} stroke="var(--color-gray-400)" strokeDasharray="3 3" />
        {!bars && chart.series.map((s) => {
          const v = s.points[i]?.[1] ?? null;
          return v === null ? null : <circle key={s.part} cx={cx} cy={g.y(v)} r={4} fill={seriesColor(chart, s)} stroke="var(--color-surface)" strokeWidth={2} />;
        })}
      </svg>
      <div role="status" className="pointer-events-none absolute top-1 z-10 whitespace-nowrap rounded-lg border border-gray-200 bg-white px-3 py-2 text-xs shadow-(--shadow-pop)"
        style={cx > g.width / 2 ? { right: g.width - cx + 12 } : { left: cx + 12 }}>
        <p className="text-[11px] text-gray-500">{clock(t, withDay)} – {clock(t + g.period, false)}</p>
        {chart.series.map((s) => {
          const v = s.points[i]?.[1] ?? null;
          return (
            <p key={s.part} className="mt-1 flex items-center gap-2">
              <span className="h-0.5 w-3 rounded-full" style={{ background: seriesColor(chart, s) }} aria-hidden />
              <b className="font-semibold tabular-nums text-gray-900">{v === null ? 'No data' : metric(v, chart.unit)}</b>
              {chart.series.length > 1 && <span className="text-gray-500">{seriesName(s)}</span>}
            </p>
          );
        })}
        {outage && <p className="mt-1 font-medium text-danger">{outage.label} was down</p>}
      </div>
    </>
  );
}

/** Everything that stays still while the pointer moves. */
const Plot = memo(function Plot({ chart, g, ticks, marks }: { chart: MonitorChart; g: Geometry; ticks: number[]; marks: Marks }) {
  const points = chart.series[0].points;
  const from = points[0][0], to = points[points.length - 1][0] + g.period;
  const right = g.left + g.plotW, base = TOP + g.plotH;
  const step = g.plotW / points.length, gap = Math.min(2, step * 0.25);
  const cx = (t: number) => g.x(t + g.period / 2).toFixed(1);
  const inside = (t: number) => t > from && t < to;
  return (
    <svg width={g.width} height={g.height} className="block" aria-hidden>
      {ticks.map((v) => (
        <g key={v}>
          <line x1={g.left} x2={right} y1={g.y(v)} y2={g.y(v)} stroke="var(--color-line)" strokeDasharray={v ? '2 4' : undefined} />
          <text x={g.left - 8} y={g.y(v) + 3.5} textAnchor="end" fontSize={10.5} fill="var(--color-muted)">{axisLabel(v, chart.unit)}</text>
        </g>
      ))}
      {timeTicks(from, to, g.plotW / 64).map((t) => {
        const at = g.x(t);
        return at < g.left + 12 || at > right - 12 ? null : (
          <text key={t} x={at} y={g.height - 5} textAnchor="middle" fontSize={10.5} fill="var(--color-muted)">{tickLabel(t)}</text>
        );
      })}
      {marks.outages.filter((o) => o.from < to && o.to > from).map((o) => {
        const a = g.x(Math.max(o.from, from)), b = g.x(Math.min(o.to, to));
        return <rect key={`${o.from}${o.label}`} x={a} width={Math.max(2, b - a)} y={TOP} height={g.plotH} fill="var(--viz-error)" opacity={0.13} />;
      })}
      {marks.deployedAt !== null && inside(marks.deployedAt) && (
        <g>
          <line x1={g.x(marks.deployedAt)} x2={g.x(marks.deployedAt)} y1={TOP} y2={base} stroke="var(--color-primary-300)" strokeDasharray="4 3" />
          <path d={`M${g.x(marks.deployedAt) - 4},${TOP - 6}h8l-4,6z`} fill="var(--color-primary-300)" />
        </g>
      )}
      {chart.series.map((s) => {
        const color = seriesColor(chart, s);
        if (chart.kind === 'bar') {
          return (
            <g key={s.part} fill={color}>
              {s.points.map(([t, v]) => (v ? (
                <rect key={t} x={g.x(t) + gap / 2} width={Math.max(1, step - gap)} y={g.y(v)} height={Math.max(1.5, base - g.y(v))} rx={Math.min(2, step / 4)} />
              ) : null))}
            </g>
          );
        }
        // Runs of neighbouring values: a gap in the data stays a gap in the chart.
        const runs: [number, number][][] = [];
        s.points.forEach(([t, v], i) => {
          if (v === null) return;
          if (i && s.points[i - 1][1] !== null) runs[runs.length - 1].push([t, v]); else runs.push([[t, v]]);
        });
        return (
          <g key={s.part}>
            {runs.map((run) => {
              if (run.length === 1) return <circle key={run[0][0]} cx={cx(run[0][0])} cy={g.y(run[0][1])} r={2.5} fill={color} />;
              const path = run.map(([t, v], i) => `${i ? 'L' : 'M'}${cx(t)},${g.y(v).toFixed(1)}`).join('');
              return (
                <g key={run[0][0]}>
                  {chart.series.length === 1 && <path d={`${path}L${cx(run[run.length - 1][0])},${base}L${cx(run[0][0])},${base}Z`} fill={color} opacity={0.12} />}
                  <path d={path} fill="none" stroke={color} strokeWidth={1.75} strokeLinejoin="round" strokeLinecap="round" />
                </g>
              );
            })}
          </g>
        );
      })}
    </svg>
  );
});

export function ChartTable({ chart, maxHeight = 176 }: { chart: MonitorChart; maxHeight?: number }) {
  const rows = chart.series[0].points.map((_, i) => i).filter((i) => chart.series.some((s) => s.points[i]?.[1] != null)).reverse();
  return (
    <div className="overflow-y-auto" style={{ maxHeight }} tabIndex={0} role="region" aria-label={`${chart.title}, table`}>
      <table className="w-full text-left text-xs">
        <thead className="sticky top-0 bg-white text-gray-500">
          <tr><th className="py-1.5 font-medium">Time</th>{chart.series.map((s) => <th key={s.part} className="py-1.5 pr-2 text-right font-medium">{chart.series.length > 1 ? seriesName(s) : 'Value'}</th>)}</tr>
        </thead>
        <tbody className="tabular-nums text-gray-700">
          {rows.map((i) => (
            <tr key={i} className="border-t border-gray-100">
              <td className="py-1.5">{clock(chart.series[0].points[i][0], true)}</td>
              {chart.series.map((s) => { const v = s.points[i]?.[1] ?? null; return <td key={s.part} className="py-1.5 pr-2 text-right">{v === null ? '—' : metric(v, chart.unit)}</td>; })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function ChartPlot({ chart, period, marks, height, onZoom }: {
  chart: MonitorChart; period: number; marks: Marks; height: number; onZoom: (from: number, to: number) => void;
}) {
  const store = useContext(CursorContext);
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  const [drag, setDrag] = useState<{ from: number; to: number } | null>(null);
  useLayoutEffect(() => {
    const el = box.current;
    if (!el) return;
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const points = chart.series[0]?.points ?? [];
  const { g, ticks } = useMemo(() => {
    const all = chart.series.flatMap((s) => values(s.points));
    const ticks = valueTicks(all.length ? Math.max(...all) : 0, chart.unit);
    const max = Math.max(ticks[ticks.length - 1], ...all);
    const left = 14 + 6 * Math.max(...ticks.map((t) => axisLabel(t, chart.unit).length));
    const plotW = Math.max(0, width - left - RIGHT), plotH = height - TOP - BOTTOM;
    const from = points[0]?.[0] ?? 0, span = Math.max(1, points.length) * period;
    const g: Geometry = { width, height, left, plotW, plotH, max, period, x: (t) => left + ((t - from) / span) * plotW, y: (v) => TOP + plotH * (1 - v / max) };
    return { g, ticks };
  }, [chart, points, width, height, period]);

  if (!chart.series.some((s) => values(s.points).length)) {
    return <div ref={box} className="flex items-center justify-center rounded-lg border border-dashed border-gray-200 text-xs text-gray-500" style={{ height }}>No data in this period</div>;
  }
  const indexAt = (e: PointerEvent) => {
    const i = Math.floor(((e.clientX - e.currentTarget.getBoundingClientRect().left - g.left) / g.plotW) * points.length);
    return i >= 0 && i < points.length ? i : null;
  };
  const onMove = (e: PointerEvent) => {
    const i = indexAt(e);
    store.set(i === null ? null : { time: points[i][0], chart: chart.id });
    if (drag && i !== null) setDrag({ ...drag, to: i });
  };
  const onUp = () => {
    if (drag) {
      const [a, b] = [Math.min(drag.from, drag.to), Math.max(drag.from, drag.to)];
      if (b - a >= 2) onZoom(points[a][0], points[b][0] + period);
    }
    setDrag(null);
  };
  const onKey = (e: KeyboardEvent) => {
    const move = e.key === 'ArrowLeft' ? -1 : e.key === 'ArrowRight' ? 1 : 0;
    if (!move) return;
    e.preventDefault();
    const now = store.get(), at = now?.chart === chart.id ? points.findIndex(([t]) => t === now.time) : -1;
    const next = Math.min(points.length - 1, Math.max(0, at < 0 ? (move > 0 ? 0 : points.length - 1) : at + move));
    store.set({ time: points[next][0], chart: chart.id });
  };
  const [a, b] = drag ? [Math.min(drag.from, drag.to), Math.max(drag.from, drag.to)] : [0, 0];
  return (
    <div ref={box} className="relative cursor-crosshair touch-pan-y select-none rounded-sm" style={{ height }} role="img" tabIndex={0}
      aria-label={`${chart.title}. Use the left and right arrow keys to read values.`}
      onPointerDown={(e) => {
        const i = indexAt(e);
        if (e.pointerType !== 'mouse' || e.button !== 0 || i === null) return;
        e.currentTarget.setPointerCapture?.(e.pointerId);
        setDrag({ from: i, to: i });
      }}
      onPointerMove={onMove} onPointerUp={onUp} onPointerCancel={() => setDrag(null)}
      onPointerLeave={() => { if (!drag) store.set(null); }} onBlur={() => store.set(null)} onKeyDown={onKey}
    >
      {width > 0 && <Plot chart={chart} g={g} ticks={ticks} marks={marks} />}
      {drag && b > a && <div className="pointer-events-none absolute rounded-sm border-x border-primary-300 bg-primary/10" style={{ left: g.x(points[a][0]), width: g.x(points[b][0] + period) - g.x(points[a][0]), top: TOP, height: g.plotH }} />}
      {width > 0 && <CursorLayer chart={chart} g={g} marks={marks} />}
    </div>
  );
}

export default function MetricChart({ chart, period, marks, asTable, onZoom, onExpand, className = '' }: {
  className?: string; chart: MonitorChart; period: number; marks: Marks; asTable: boolean; onZoom: (from: number, to: number) => void; onExpand: () => void;
}) {
  const multi = chart.series.length > 1;
  const all = chart.series.flatMap((s) => values(s.points));
  return (
    <figure className={`card min-w-0 px-4 pb-2.5 pt-3 ${className}`}>
      <figcaption className="flex min-h-6 items-center gap-1.5">
        <p className="truncate text-[13px] font-semibold text-gray-800">{chart.title}</p>
        <span title={chart.about} className="shrink-0 text-gray-400"><Info size={13} aria-hidden /><span className="sr-only">{chart.about}</span></span>
        <span className="flex-1" />
        {!multi && all.length > 0 && <Headline chart={chart} />}
        <button type="button" onClick={onExpand} className="-mr-1.5 shrink-0 rounded-md p-1 text-gray-400 transition-colors hover:bg-gray-100 hover:text-gray-700" aria-label={`Enlarge ${chart.title}`} title="Enlarge">
          <Maximize2 size={13} />
        </button>
      </figcaption>
      <div className="mt-2">{asTable && all.length ? <ChartTable chart={chart} /> : <ChartPlot chart={chart} period={period} marks={marks} height={168} onZoom={onZoom} />}</div>
      {all.length > 0 && (
        <div className="mt-1 flex min-h-5 items-center text-[11px] tabular-nums text-gray-500">
          {multi ? <Legend chart={chart} /> : (
            <span>avg <b className="font-medium text-gray-700">{metric(sum(all) / all.length, chart.unit)}</b><span className="mx-1.5">·</span>max <b className="font-medium text-gray-700">{metric(Math.max(...all), chart.unit)}</b>{chart.kind === 'bar' && ` per ${period < 3600 ? `${period / 60} min` : 'hour'}`}</span>
          )}
        </div>
      )}
    </figure>
  );
}
