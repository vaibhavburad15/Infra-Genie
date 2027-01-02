/** All charts of a project in groups, zoomed together. */
import { useEffect, useMemo, useRef, useState } from 'react';
import { Activity, Cpu, Database, ScrollText, X, ZoomOut, type LucideIcon } from 'lucide-react';
import type { MonitorChart } from '@/api';
import { CursorContext, CursorStore } from './cursor';
import { dateTime, metric } from './format';
import MetricChart, { ChartPlot, ChartTable, seriesColor, seriesName, type Marks } from './MetricChart';
import { sum, values } from './scale';

const GROUPS: { title: string; icon: LucideIcon; has: (c: MonitorChart) => boolean }[] = [
  { title: 'Traffic', icon: Activity, has: (c) => !['cpu', 'memory'].includes(c.id) && c.series[0]?.part !== 'database' },
  { title: 'Server', icon: Cpu, has: (c) => ['cpu', 'memory'].includes(c.id) },
  { title: 'Database', icon: Database, has: (c) => c.series[0]?.part === 'database' && !['cpu', 'memory'].includes(c.id) },
];

function Enlarged({ chart, period, marks, onZoom, onClose }: {
  chart: MonitorChart; period: number; marks: Marks; onZoom: (from: number, to: number) => void; onClose: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  return (
    <dialog ref={dialog} onClose={onClose} onClick={(e) => { if (e.target === dialog.current) dialog.current?.close(); }} aria-label={chart.title}
      className="m-auto w-[min(1180px,calc(100vw-24px))] max-w-none rounded-2xl border border-gray-200 bg-white p-0 text-gray-800 shadow-(--shadow-pop) backdrop:bg-black/50">
      <div className="p-4 sm:p-6">
        <div className="flex items-start gap-3">
          <div className="min-w-0 flex-1">
            <h3 className="text-base font-semibold text-gray-900">{chart.title}</h3>
            <p className="text-[13px] text-gray-500">{chart.about}</p>
          </div>
          <button type="button" onClick={() => dialog.current?.close()} className="btn btn-ghost btn-sm btn-icon" aria-label="Close" title="Close"><X size={16} /></button>
        </div>
        <div className="mt-4"><ChartPlot chart={chart} period={period} marks={marks} height={340} onZoom={onZoom} /></div>
        <div className="mt-4 overflow-x-auto">
          <table className="w-full text-left text-[13px] tabular-nums">
            <thead className="text-xs text-gray-500"><tr>{['Series', 'Lowest', 'Average', 'Highest', ...(chart.kind === 'bar' ? ['Total'] : ['Latest'])].map((h, i) => <th key={h} className={`pb-1.5 font-medium ${i ? 'text-right' : ''}`}>{h}</th>)}</tr></thead>
            <tbody>
              {chart.series.map((s) => {
                const v = values(s.points);
                const cells = v.length ? [Math.min(...v), sum(v) / v.length, Math.max(...v), chart.kind === 'bar' ? sum(v) : v[v.length - 1]] : [];
                return (
                  <tr key={s.part} className="border-t border-gray-100">
                    <td className="py-2"><span className="mr-2 inline-block h-0.5 w-3.5 rounded-full align-middle" style={{ background: seriesColor(chart, s) }} />{seriesName(s)}</td>
                    {cells.length ? cells.map((c, i) => <td key={i} className="py-2 text-right font-medium text-gray-900">{metric(c, chart.unit)}</td>) : <td colSpan={4} className="py-2 text-right text-gray-500">No data</td>}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        <div className="mt-4 border-t border-gray-200 pt-3"><ChartTable chart={chart} maxHeight={200} /></div>
      </div>
    </dialog>
  );
}

/** Panel widths on a six-column grid, so that the last row is always filled. */
function width(i: number, n: number): string {
  const two = n % 2 && i === n - 1 ? '@2xl:col-span-6' : '@2xl:col-span-3';
  const rest = n % 3, last = n === 4 ? 4 : rest === 1 ? 1 : rest;
  const three = i < n - last ? '@5xl:col-span-2' : last === 1 ? '@5xl:col-span-6' : '@5xl:col-span-3';
  return `${two} ${three}`;
}

export default function Metrics({ charts, period, marks, asTable, zoom, onZoom, onLogs, opened, onOpen }: {
  charts: MonitorChart[]; period: number; marks: Marks; asTable: boolean;
  zoom: [number, number] | null; onZoom: (zoom: [number, number] | null) => void; onLogs?: (until: number) => void;
  opened: string | null; onOpen: (id: string | null) => void;
}) {
  const [cursor] = useState(() => new CursorStore());
  const shown = useMemo(() => (!zoom ? charts : charts.map((c) => ({
    ...c, series: c.series.map((s) => ({ ...s, points: s.points.filter(([t]) => t >= zoom[0] && t < zoom[1]) })),
  }))).filter((c) => c.series[0]?.points.length), [charts, zoom]);
  const zoomTo = (from: number, to: number) => onZoom([from, to]);
  const big = shown.find((c) => c.id === opened);
  return (
    <CursorContext.Provider value={cursor}>
      <div className="@container space-y-5">
        {zoom && (
          <div className="flex flex-wrap items-center gap-2 rounded-lg border border-primary-200 bg-primary-50 px-3 py-2 text-[13px] text-gray-700">
            <span>Showing <b className="font-semibold text-gray-900">{dateTime(zoom[0] * 1000)} – {dateTime(zoom[1] * 1000)}</b></span>
            <span className="flex-1" />
            {onLogs && <button type="button" onClick={() => onLogs(zoom[1] * 1000)} className="btn btn-ghost btn-sm"><ScrollText size={13} /> Logs from this time</button>}
            <button type="button" onClick={() => onZoom(null)} className="btn btn-secondary btn-sm"><ZoomOut size={13} /> Reset zoom</button>
          </div>
        )}
        {zoom && !shown.length && <p className="card px-5 py-8 text-center text-sm text-gray-500">The time you zoomed to has passed out of this period. Reset the zoom to see the charts.</p>}
        {GROUPS.map((group) => {
          const list = shown.filter(group.has);
          return list.length ? (
            <section key={group.title} aria-label={group.title}>
              <h2 className="mb-2.5 flex items-center gap-2 text-[13px] font-semibold text-gray-600"><group.icon size={15} /> {group.title}<span className="h-px flex-1 bg-gray-200" /></h2>
              <div className="grid grid-cols-1 gap-3 @2xl:grid-cols-6">
                {list.map((c, i) => <MetricChart key={c.id} className={width(i, list.length)} chart={c} period={period} marks={marks} asTable={asTable} onZoom={zoomTo} onExpand={() => onOpen(c.id)} />)}
              </div>
            </section>
          ) : null;
        })}
      </div>
      {big && <Enlarged chart={big} period={period} marks={marks} onZoom={zoomTo} onClose={() => onOpen(null)} />}
    </CursorContext.Provider>
  );
}
