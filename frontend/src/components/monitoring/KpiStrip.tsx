/** The key numbers of a project with their recent course. */
import type { ReactNode } from 'react';
import { AlertTriangle } from 'lucide-react';
import type { MonitorChart, MonitoredProject } from '@/api';
import { elapsed, metric, percent } from './format';
import { seriesColor } from './MetricChart';
import { sum, values } from './scale';

function Spark({ chart }: { chart: MonitorChart }) {
  const s = chart.series[0], points = s.points, all = values(points);
  const color = seriesColor(chart, s);
  if (all.length < 2) return <div className="h-8" />;
  const max = Math.max(...all) || 1, W = 100, H = 30, n = points.length;
  const y = (v: number) => H - 1 - (v / max) * (H - 4);
  let open = false;
  const path = points.map(([, v], i) => {
    if (v === null) { open = false; return ''; }
    const p = `${open ? 'L' : 'M'}${((i + 0.5) / n * W).toFixed(2)},${y(v).toFixed(2)}`;
    open = true;
    return p;
  }).join('');
  return (
    <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" className="h-8 w-full" aria-hidden>
      {chart.kind === 'bar'
        ? points.map(([t, v], i) => (v ? <rect key={t} x={i / n * W} width={W / n * 0.8} y={y(v)} height={H - y(v)} fill={color} opacity={0.75} /> : null))
        : <path d={path} fill="none" stroke={color} strokeWidth={1.5} vectorEffect="non-scaling-stroke" strokeLinejoin="round" strokeLinecap="round" />}
    </svg>
  );
}

/** The last 24 hours of all parts together; the worst part decides. */
function UptimeBars({ project }: { project: MonitoredProject }) {
  const cells = project.parts[0]?.timeline ?? [];
  return (
    <div className="flex h-8 items-end gap-px pb-0.5" aria-hidden>
      {cells.map((c, i) => {
        const all = project.parts.flatMap((p) => p.timeline?.[i] ?? []);
        const tone = !all.some((x) => x.checks) ? 'bg-gray-200' : all.some((x) => x.checks && x.failed === x.checks) ? 'bg-red-500' : all.some((x) => x.failed) ? 'bg-amber-500' : 'bg-emerald-500';
        return <span key={c.t} className={`h-5 min-w-0 flex-1 rounded-[1px] ${tone}`} />;
      })}
    </div>
  );
}

function Tile({ label, value, note, warn, chart, graph, onClick }: {
  label: string; value: string; note: string; warn?: string | null; chart?: MonitorChart; graph?: ReactNode; onClick?: () => void;
}) {
  const body = (
    <>
      <p className="truncate text-xs font-medium text-gray-500">{label}</p>
      <p className="mt-1 text-[22px] font-semibold leading-7 tabular-nums tracking-tight text-gray-900">{value}</p>
      <p className="flex h-4 items-center gap-1 truncate text-[11px] text-gray-500">{warn ? <><AlertTriangle size={11} className="shrink-0 text-warning" /><span className="truncate text-warning">{warn}</span></> : <span className="truncate">{note}</span>}</p>
      <div className="mt-2">{graph ?? (chart ? <Spark chart={chart} /> : <div className="h-8" />)}</div>
    </>
  );
  return onClick
    ? <button type="button" onClick={onClick} className="card min-w-0 px-4 pb-2 pt-3 text-left transition-shadow hover:border-primary-200 hover:shadow-(--shadow-pop)" title={`Open the ${label.toLowerCase()} chart`}>{body}</button>
    : <div className="card min-w-0 px-4 pb-2 pt-3">{body}</div>;
}

export default function KpiStrip({ project, charts, rangeLabel, onOpen }: {
  project: MonitoredProject; charts?: MonitorChart[]; rangeLabel: string; onOpen: (chartId: string) => void;
}) {
  const day = project.uptime['24h'], week = project.uptime['7d'];
  const find = (...ids: string[]) => charts?.find((c) => ids.includes(c.id) && values(c.series[0]?.points ?? []).length);
  const latest = (c: MonitorChart) => { const v = values(c.series[0].points); return v[v.length - 1]; };
  const response = find('outside_response'), requests = find('requests', 'frontend_requests'), errors = find('errors');
  const cpu = find('cpu'), memory = find('memory'), total = requests ? sum(values(requests.series[0].points)) : 0;
  const failed = errors ? sum(values(errors.series[0].points)) : 0;
  const load = (v: number) => (v >= 80 ? 'Running high' : null);
  return (
    <div className="grid grid-cols-[repeat(auto-fit,minmax(140px,1fr))] gap-3" aria-label="Key numbers">
      <Tile label="Uptime, 24 hours" value={percent(day?.percent)} graph={<UptimeBars project={project} />}
        note={!day ? 'not measured yet' : Date.now() - new Date(day.since).getTime() < 23 * 3600_000 ? `measured for ${elapsed(day.since)}` : `7 days: ${percent(week?.percent)}`} />
      {!charts && ['Response time', 'Requests', 'Server errors', 'CPU', 'Memory'].map((l) => <Tile key={l} label={l} value="…" note="loading" />)}
      {response && <Tile label="Response time" value={metric(latest(response), 'ms')} note="latest outside check" chart={response} onClick={() => onOpen(response.id)} />}
      {requests && <Tile label="Requests" value={metric(total, 'count')} note={rangeLabel} chart={requests} onClick={() => onOpen(requests.id)} />}
      {errors && <Tile label="Server errors" value={metric(failed, 'count')} note={failed ? rangeLabel : `none, ${rangeLabel}`}
        warn={failed && total ? `${failed / total < 0.001 ? '<0.1' : +(100 * failed / total).toFixed(1)}% of requests` : null} chart={errors} onClick={() => onOpen(errors.id)} />}
      {cpu && <Tile label="CPU" value={metric(latest(cpu), 'percent')} note="latest" warn={load(latest(cpu))} chart={cpu} onClick={() => onOpen(cpu.id)} />}
      {memory && <Tile label="Memory" value={metric(latest(memory), 'percent')} note="latest" warn={load(latest(memory))} chart={memory} onClick={() => onOpen(memory.id)} />}
    </div>
  );
}
