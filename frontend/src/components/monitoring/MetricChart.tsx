/** One chart (line or bars) with axis, hover/keyboard readout and a table form. */
import { useLayoutEffect, useRef, useState, type KeyboardEvent } from 'react';
import type { MonitorChart } from '@/api';
import { metric } from './format';

const PART_NAME: Record<string, string> = { frontend: 'Frontend', backend: 'Backend', database: 'Database' };
const color = (part: string) => `var(--viz-${part})`;
const HEIGHT = 150, LEFT = 46, RIGHT = 8, TOP = 8, BOTTOM = 20;

/** A round axis maximum with three even steps below it. */
function axisMax(highest: number, unit: MonitorChart['unit']): number {
  const least = unit === 'percent' ? 10 : unit === 'ms' ? 100 : unit === 'gb' ? 1 : 4;
  const value = Math.max(highest, least);
  const power = 10 ** Math.floor(Math.log10(value));
  const max = [1, 2, 4, 5, 8, 10].map((n) => n * power).find((n) => n >= value) ?? value;
  return unit === 'percent' ? Math.min(max, Math.max(100, highest)) : max;
}

export default function MetricChart({ chart, periodSeconds, asTable }: {
  chart: MonitorChart; periodSeconds: number; asTable: boolean;
}) {
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  const [active, setActive] = useState<number | null>(null);
  useLayoutEffect(() => {
    const el = box.current;
    if (!el) return;
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const times = chart.series[0]?.points.map(([t]) => t) ?? [];
  const known = chart.series.flatMap((s) => s.points.flatMap(([, v]) => (v === null ? [] : [v])));
  const empty = !known.length;
  const bars = chart.kind === 'bar';
  const total = known.reduce((a, b) => a + b, 0);
  const multi = chart.series.length > 1;
  const name = (s: MonitorChart['series'][number]) => s.label ?? PART_NAME[s.part] ?? s.part;
  const time = (t: number) => new Date(t * 1000).toLocaleString(undefined, {
    ...(times.length && times[times.length - 1] - times[0] > 23 * 3600 ? { day: 'numeric', month: 'short' } as const : {}),
    hour: '2-digit', minute: '2-digit',
  });

  const plotWidth = Math.max(0, width - LEFT - RIGHT), plotHeight = HEIGHT - TOP - BOTTOM;
  const max = axisMax(empty ? 0 : Math.max(...known), chart.unit);
  const step = plotWidth / Math.max(1, times.length);
  const x = (i: number) => LEFT + step * (i + 0.5);
  const y = (v: number) => TOP + plotHeight * (1 - v / max);
  const line = (points: [number, number | null][]) => points
    .map(([, v], i) => (v === null ? '' : `${i && points[i - 1][1] !== null ? 'L' : 'M'}${x(i).toFixed(1)},${y(v).toFixed(1)}`)).join('');

  const onKey = (e: KeyboardEvent) => {
    const move = e.key === 'ArrowLeft' ? -1 : e.key === 'ArrowRight' ? 1 : 0;
    if (!move) return;
    e.preventDefault();
    setActive((a) => Math.min(times.length - 1, Math.max(0, (a ?? (move > 0 ? -1 : times.length)) + move)));
  };
  const labelEvery = Math.max(1, Math.ceil(times.length / Math.max(2, Math.floor(plotWidth / 110))));
  const barGap = Math.min(2, step * 0.25);

  return (
    <figure className="card min-w-0 p-4">
      <figcaption className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="text-sm font-semibold text-gray-800">{chart.title}</p>
          <p className="text-xs leading-4 text-gray-500">{chart.about}</p>
        </div>
        {!empty && !multi && (
          <div className="shrink-0 text-right">
            <p className="text-lg font-semibold leading-6 tabular-nums text-gray-900">{metric(bars ? total : known[known.length - 1], chart.unit)}</p>
            <p className="text-xs text-gray-500">{bars ? 'in total' : `now · highest ${metric(Math.max(...known), chart.unit)}`}</p>
          </div>
        )}
      </figcaption>
      {multi && (
        <ul className="mt-2 flex flex-wrap gap-x-4 gap-y-1">
          {chart.series.map((s) => {
            const values = s.points.flatMap(([, v]) => (v === null ? [] : [v]));
            return (
              <li key={s.part} className="flex items-center gap-1.5 text-xs text-gray-600">
                <span className="h-0.5 w-3.5 rounded-full" style={{ background: color(s.part) }} aria-hidden />
                {name(s)} <b className="font-semibold tabular-nums text-gray-800">{values.length ? metric(values[values.length - 1], chart.unit) : '—'}</b>
              </li>
            );
          })}
        </ul>
      )}

      <div ref={box} className="relative mt-3">
        {empty ? (
          <p className="flex items-center justify-center text-[13px] text-gray-500" style={{ height: HEIGHT }}>No data for this period yet.</p>
        ) : asTable ? (
          <div className="max-h-60 overflow-y-auto" tabIndex={0} role="region" aria-label={`${chart.title}, table`}>
            <table className="w-full text-left text-xs">
              <thead className="sticky top-0 bg-white text-gray-500">
                <tr><th className="py-1 font-medium">Time</th>{chart.series.map((s) => <th key={s.part} className="py-1 text-right font-medium">{multi ? name(s) : 'Value'}</th>)}</tr>
              </thead>
              <tbody className="tabular-nums text-gray-700">
                {times.map((t, i) => i).reverse().filter((i) => chart.series.some((s) => s.points[i][1] !== null)).map((i) => (
                  <tr key={times[i]} className="border-t border-gray-100">
                    <td className="py-1">{time(times[i])}</td>
                    {chart.series.map((s) => { const v = s.points[i][1]; return <td key={s.part} className="py-1 text-right">{v === null ? '—' : metric(v, chart.unit)}</td>; })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <>
            <svg
              width={width} height={HEIGHT} className="block rounded" role="img" tabIndex={0}
              aria-label={`${chart.title}. Use the left and right arrow keys to read values.`}
              onPointerMove={(e) => {
                const i = Math.floor((e.clientX - e.currentTarget.getBoundingClientRect().left - LEFT) / step);
                setActive(i >= 0 && i < times.length ? i : null);
              }}
              onPointerLeave={() => setActive(null)} onBlur={() => setActive(null)} onKeyDown={onKey}
            >
              {[0, 0.5, 1].map((f) => (
                <g key={f}>
                  <line x1={LEFT} x2={width - RIGHT} y1={y(max * f)} y2={y(max * f)} stroke="var(--color-line)" />
                  <text x={LEFT - 6} y={y(max * f) + 4} textAnchor="end" fontSize={11} fill="var(--color-muted)">{metric(max * f, chart.unit)}</text>
                </g>
              ))}
              {times.map((t, i) => (i % labelEvery === Math.floor(labelEvery / 2) ? (
                <text key={t} x={x(i)} y={HEIGHT - 4} textAnchor="middle" fontSize={11} fill="var(--color-muted)">{time(t)}</text>
              ) : null))}
              {active !== null && !bars && <line x1={x(active)} x2={x(active)} y1={TOP} y2={TOP + plotHeight} stroke="var(--color-gray-400)" />}
              {chart.series.map((s) => (bars ? (
                <g key={s.part} fill={color(s.part)}>
                  {s.points.map(([t, v], i) => (v ? (
                    <rect key={t} x={LEFT + step * i + barGap / 2} width={Math.max(1, step - barGap)} y={y(v)} height={Math.max(1, TOP + plotHeight - y(v))}
                      rx={Math.min(2, step / 4)} opacity={active === null || active === i ? 1 : 0.45} />
                  ) : null))}
                </g>
              ) : (
                <g key={s.part}>
                  <path d={line(s.points)} fill="none" stroke={color(s.part)} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
                  {/* A value with a gap on both sides has no line, so it gets a dot. */}
                  {s.points.map(([t, v], i) => (v !== null && (s.points[i - 1]?.[1] ?? null) === null && (s.points[i + 1]?.[1] ?? null) === null
                    ? <circle key={t} cx={x(i)} cy={y(v)} r={2.5} fill={color(s.part)} /> : null))}
                  {active !== null && s.points[active][1] !== null && (
                    <circle cx={x(active)} cy={y(s.points[active][1]!)} r={4} fill={color(s.part)} stroke="var(--color-surface)" strokeWidth={2} />
                  )}
                </g>
              )))}
            </svg>
            {active !== null && (
              <div
                role="status"
                className="pointer-events-none absolute top-1 z-10 whitespace-nowrap rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs shadow-(--shadow-pop)"
                style={x(active) > width / 2 ? { right: width - x(active) + 10 } : { left: x(active) + 10 }}
              >
                <p className="text-gray-500">{time(times[active])}{bars && ` – ${new Date((times[active] + periodSeconds) * 1000).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })}`}</p>
                {chart.series.map((s) => {
                  const v = s.points[active][1];
                  return (
                    <p key={s.part} className="mt-0.5 flex items-center gap-1.5">
                      <span className="h-0.5 w-3 rounded-full" style={{ background: color(s.part) }} aria-hidden />
                      <b className="font-semibold tabular-nums text-gray-900">{v === null ? 'No data' : metric(v, chart.unit)}</b>
                      {multi && <span className="text-gray-500">{name(s)}</span>}
                    </p>
                  );
                })}
              </div>
            )}
          </>
        )}
      </div>
    </figure>
  );
}
