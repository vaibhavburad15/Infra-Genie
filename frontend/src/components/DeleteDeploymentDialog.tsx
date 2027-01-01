import { useState } from 'react';
import { Loader, Trash2 } from 'lucide-react';
import { deleteDeployment, type Deployment } from '@/api';

interface DeleteDeploymentDialogProps {
  deployment: Deployment;
  projectName?: string;
  onClose: () => void;
  onDeleted: () => void;
}

/** Confirms, then deletes, a deployment record. The API refuses while AWS resources exist. */
export default function DeleteDeploymentDialog({ deployment, projectName, onClose, onDeleted }: DeleteDeploymentDialogProps) {
  const [busy, setBusy]   = useState(false);
  const [error, setError] = useState('');

  const remove = async () => {
    try {
      setBusy(true);
      setError('');
      await deleteDeployment(deployment.id);
      onDeleted();
    } catch (e: any) {
      setError(e.message || 'Could not delete the deployment.');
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
        role="dialog" aria-modal="true" aria-labelledby="delete-deployment-title"
        className="bg-white rounded-xl shadow-2xl w-full max-w-lg p-6 space-y-4"
        onClick={(e) => e.stopPropagation()}
      >
        <div>
          <h2 id="delete-deployment-title" className="text-gray-900 font-semibold text-lg">
            Delete this deployment of {projectName ?? 'the project'}?
          </h2>
          <p className="text-gray-500 text-xs font-mono mt-1">{deployment.id}</p>
          <p className="text-gray-600 text-sm mt-2">
            {deployment.status === 'planning' && 'Planning will be cancelled. '}
            The plan, its logs and generated files are permanently removed. The project is kept.
            A deployment that still has resources in AWS must be rolled back first.
          </p>
        </div>

        {error && <p className="text-red-600 text-sm" role="alert">{error}</p>}

        <div className="flex justify-end gap-2 pt-1">
          <button autoFocus disabled={busy} onClick={onClose} className="btn btn-secondary btn-sm">Cancel</button>
          <button disabled={busy} onClick={() => void remove()} className="btn btn-danger btn-sm">
            {busy ? <Loader size={13} className="animate-spin" /> : <Trash2 size={13} />}
            {busy ? 'Deleting…' : 'Delete'}
          </button>
        </div>
      </div>
    </div>
  );
}
