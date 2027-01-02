/** Wording for what a report says happened. */
import type { ReportOutcome } from '@/api';

export const OUTCOME: Record<ReportOutcome, { label: string; badge: string; dot: string; headline: string }> = {
  deployed: { label: 'Deployed', badge: 'badge-success', dot: 'bg-emerald-500', headline: 'The deployment finished and every check passed.' },
  checks_failed: { label: 'Deployed, check failed', badge: 'badge-warning', dot: 'bg-amber-500', headline: 'Everything was created, but the health check at the end did not pass.' },
  failed: { label: 'Failed', badge: 'badge-danger', dot: 'bg-red-500', headline: 'The deployment stopped before it was finished.' },
  rolled_back: { label: 'Rolled back', badge: 'badge-neutral', dot: 'bg-gray-400', headline: 'The deployment was removed from AWS.' },
  rollback_failed: { label: 'Rollback failed', badge: 'badge-danger', dot: 'bg-red-500', headline: 'The rollback stopped before everything was removed.' },
};

export const isRollback = (outcome: ReportOutcome) => outcome === 'rolled_back' || outcome === 'rollback_failed';

export const usd = (value: number) => `$${Math.round(value).toLocaleString('en-US')}`;

/** One amount when both ends round to the same. */
export const usdRange = (low: number, high: number) => [...new Set([usd(low), usd(high)])].join('–');

export const fullDate = (value: string) =>
  new Date(value).toLocaleString(undefined, { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false });
