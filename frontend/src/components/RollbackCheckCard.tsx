import { useState } from 'react';
import { AlertTriangle, CheckCircle2, Loader, SearchCheck } from 'lucide-react';
import { checkRollback, timeAgo, type RollbackCheck } from '@/api';

interface RollbackCheckCardProps {
  deploymentId: string;
  status: string;
  check: RollbackCheck | null;
  onStarted: () => void;
}

/** Asks AWS whether everything a rollback had to remove is really gone. */
export default function RollbackCheckCard({ deploymentId, status, check, onStarted }: RollbackCheckCardProps) {
  const [starting, setStarting] = useState(false);
  const [error, setError]       = useState('');

  const checking = starting || check?.status === 'checking';
  const remaining = check?.remaining ?? [];

  const start = async () => {
    try {
      setStarting(true);
      setError('');
      await checkRollback(deploymentId);
      onStarted();
    } catch (e: any) {
      setError(e.message || 'Could not start the check.');
    } finally {
      setStarting(false);
    }
  };

  return (
    <div className="card px-5 py-4 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="section-title">Check AWS for leftovers</h2>
          <p className="text-gray-500 text-xs mt-0.5">
            Looks up each resource of this deployment in AWS. Nothing is changed or deleted.
          </p>
        </div>
        <button disabled={checking} onClick={() => void start()} className="btn btn-secondary btn-sm">
          {checking ? <Loader size={14} className="animate-spin" /> : <SearchCheck size={14} />}
          {checking ? 'Checking…' : check ? 'Check again' : 'Check AWS'}
        </button>
      </div>

      <div aria-live="polite" className="text-sm">
        {error && <p className="text-red-600">{error}</p>}
        {!checking && check?.status === 'clean' && (
          <p className="flex items-start gap-2 text-emerald-700">
            <CheckCircle2 size={15} className="mt-0.5 flex-shrink-0" />
            All {check.checked} recorded resources are gone from AWS.
          </p>
        )}
        {!checking && check?.status === 'found' && (
          <div className="space-y-2">
            <p className="flex items-start gap-2 text-red-700">
              <AlertTriangle size={15} className="mt-0.5 flex-shrink-0" />
              <span>
                {remaining.length} of {check.checked} resources still exist in AWS and may cost money.{' '}
                {status === 'rollback_failed'
                  ? 'Retry the rollback to remove them. Some may already be deleting; databases take several minutes.'
                  : 'Check again in a few minutes. If they stay, delete them in the AWS console.'}
              </span>
            </p>
            <ul className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-1">
              {remaining.map((address) => (
                <li key={address} className="font-mono text-xs text-gray-600 truncate" title={address}>{address}</li>
              ))}
            </ul>
          </div>
        )}
        {!checking && check?.status === 'unknown' && (
          <p className="text-amber-800">
            No resource list was saved for this deployment, so it cannot be checked here. Look in the AWS console.
          </p>
        )}
        {!checking && check?.status === 'error' && (
          <p className="text-red-600 whitespace-pre-wrap">Could not check AWS: {check.error}</p>
        )}
        {!checking && check?.checked_at && (
          <p className="text-gray-400 text-xs mt-1">Checked {timeAgo(check.checked_at)}</p>
        )}
      </div>
    </div>
  );
}
