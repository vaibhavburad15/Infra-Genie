/** Round axis values and times. */
import type { MonitorChart } from '@/api';

const LEAST: Record<MonitorChart['unit'], number> = { percent: 4, ms: 10, gb: 1, count: 4 };

/** Zero and three to five round steps that cover the highest value. */
export function valueTicks(highest: number, unit: MonitorChart['unit']): number[] {
  const top = Math.max(highest, LEAST[unit]);
  const rough = top / 4, power = 10 ** Math.floor(Math.log10(rough));
  let step = ([1, 2, 2.5, 5, 10].find((n) => n * power >= rough * 0.999) ?? 10) * power;
  if (unit === 'count') step = Math.max(1, Math.ceil(step));
  const ticks = [0];
  while (ticks[ticks.length - 1] < top * 0.999) ticks.push(+(step * ticks.length).toPrecision(6));
  return unit === 'percent' && highest <= 100 ? ticks.filter((t) => t <= 100) : ticks;
}

export function axisLabel(value: number, unit: MonitorChart['unit']): string {
  if (unit === 'percent') return `${+value.toFixed(1)}%`;
  if (unit === 'ms') return value >= 1000 ? `${+(value / 1000).toFixed(1)} s` : `${+value.toFixed(1)} ms`;
  if (unit === 'gb') return `${+value.toFixed(1)} GB`;
  return value >= 1e6 ? `${+(value / 1e6).toFixed(1)}M` : value >= 1e4 ? `${+(value / 1e3).toFixed(1)}k` : value.toLocaleString();
}

const STEPS = [1, 2, 5, 10, 15, 30, 60, 120, 180, 360, 720, 1440, 2880].map((m) => m * 60);

/** Times on full minutes, hours or days in the viewer's own time zone. */
export function timeTicks(from: number, to: number, room: number): number[] {
  const step = STEPS.find((s) => (to - from) / s <= room) ?? STEPS[STEPS.length - 1];
  const shift = new Date(from * 1000).getTimezoneOffset() * 60;
  const ticks: number[] = [];
  for (let t = Math.ceil((from - shift) / step) * step + shift; t <= to; t += step) ticks.push(t);
  return ticks;
}

/** The day at midnight, otherwise the time. */
export function tickLabel(t: number): string {
  const d = new Date(t * 1000);
  return d.getHours() === 0 && d.getMinutes() === 0
    ? d.toLocaleDateString(undefined, { day: 'numeric', month: 'short' })
    : d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', hour12: false });
}

export const values = (points: [number, number | null][]) => points.flatMap(([, v]) => (v === null ? [] : [v]));
export const sum = (v: number[]) => v.reduce((a, b) => a + b, 0);
