import { useState } from 'react';
import { AlertTriangle, Loader, Undo2 } from 'lucide-react';
import { rollbackDeployment, type DeploymentResults } from '@/api';

interface RollbackDialogProps {
  deploymentId: string;
  results: DeploymentResults;
  onClose: () => void;
  onStarted: () => void;
}

/** Confirms, then starts, the removal of everything a deployment created. */
export default function RollbackDialog({ deploymentId, results, onClose, onStarted }: RollbackDialogProps) {
  const [busy, setBusy]   = useState(false);
  const [error, setError] = useState('');

  const resources = (results.plan_summary?.resources ?? []).filter((r) => r.action !== 'destroy');
  const hasDatabase = resources.some((r) => /^aws_(db_instance|rds_cluster|docdb_cluster)$/.test(r.type));

  const start = async () => {
    try {
      setBusy(true);
      setError('');
      await rollbackDeployment(deploymentId);
      onStarted();
    } catch (e: any) {
      setError(e.message || 'Could not start the rollback.');
      setBusy(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-gray-900/45 p-4"
      onClick={() => !busy && onClose()}
      onKeyDown={(e) => { if (e.key === 'Escape' && !busy) onClose(); }}
    >
      <div
        role="dialog" aria-modal="true" aria-labelledby="rollback-title"
        className="bg-white rounded-xl shadow-2xl w-full max-w-lg p-6 space-y-4"
        onClick={(e) => e.stopPropagation()}
      >
        <div>
          <h2 id="rollback-title" className="text-gray-900 font-semibold text-lg">
            Roll back {results.project_name ?? 'this deployment'}?
          </h2>
          <p className="text-gray-600 text-sm mt-1">
            This deletes everything this deployment created in AWS account{' '}
            {results.account_id_masked ?? '—'} ({results.region ?? '—'}). The application goes offline.
          </p>
        </div>

        <div className="flex items-start gap-2 bg-red-50 border border-red-200 rounded-lg px-3 py-2.5 text-red-700 text-sm">
          <AlertTriangle size={15} className="mt-0.5 flex-shrink-0" />
          <span>
            {hasDatabase
              ? 'The database and all its data will be permanently deleted. No backup is kept.'
              : 'This cannot be undone.'}
          </span>
        </div>

        {resources.length > 0 && (
          <details>
            <summary className="text-xs text-gray-600 cursor-pointer">
              Show the {resources.length} planned resources
            </summary>
            <ul className="mt-2 max-h-40 overflow-y-auto space-y-0.5">
              {resources.map((r) => (
                <li key={r.address} className="font-mono text-xs text-gray-600">{r.address}</li>
              ))}
            </ul>
          </details>
        )}

        {error && <p className="text-red-600 text-sm" role="alert">{error}</p>}

        <div className="flex justify-end gap-2 pt-1">
          <button autoFocus disabled={busy} onClick={onClose} className="btn btn-secondary btn-sm">Cancel</button>
          <button disabled={busy} onClick={() => void start()} className="btn btn-danger btn-sm">
            {busy ? <Loader size={13} className="animate-spin" /> : <Undo2 size={13} />}
            {busy ? 'Starting…' : 'Delete everything'}
          </button>
        </div>
      </div>
    </div>
  );
}
