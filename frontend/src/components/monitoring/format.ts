/** Wording and number formats shared by the monitoring screens. */
import type { MonitorChart, MonitorStatus } from '@/api';

export const STATUS: Record<MonitorStatus, { label: string; badge: string; dot: string }> = {
  up: { label: 'Up', badge: 'badge-success', dot: 'bg-emerald-500' },
  down: { label: 'Down', badge: 'badge-danger', dot: 'bg-red-500' },
  unknown: { label: 'Unknown', badge: 'badge-warning', dot: 'bg-amber-500' },
  pending: { label: 'First check running', badge: 'badge-info', dot: 'bg-blue-500' },
  not_deployed: { label: 'Not deployed', badge: 'badge-neutral', dot: 'bg-gray-400' },
};

export function duration(ms: number): string {
  const minutes = Math.floor(ms / 60_000);
  if (minutes < 1) return `${Math.max(1, Math.round(ms / 1000))} sec`;
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return minutes % 60 ? `${hours} h ${minutes % 60} min` : `${hours} h`;
  const days = Math.floor(hours / 24);
  return `${days} ${days === 1 ? 'day' : 'days'}${hours % 24 ? ` ${hours % 24} h` : ''}`;
}

export const elapsed = (from: string, to?: string | null) =>
  duration((to ? new Date(to).getTime() : Date.now()) - new Date(from).getTime());

export const percent = (value?: number | null) => (value == null ? '—' : `${value}%`);
export const millis = (value?: number | null) =>
  value == null ? '—' : value >= 1000 ? `${(value / 1000).toFixed(1)} s` : `${Math.round(value)} ms`;

export const dateTime = (value: string | number) =>
  new Date(value).toLocaleString(undefined, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false });

export function metric(value: number, unit: MonitorChart['unit']): string {
  if (unit === 'ms') return millis(value);
  if (unit === 'percent') return `${value.toFixed(value > 0 && value < 10 ? 1 : 0)}%`;
  if (unit === 'gb') return `${value.toFixed(1)} GB`;
  return value.toLocaleString(undefined, { maximumFractionDigits: value < 10 ? 1 : 0 });
}
