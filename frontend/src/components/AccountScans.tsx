/** Connected AWS accounts with the time of their last scan, and a button to scan again. */
import { useState } from 'react';
import { Cloud, RefreshCw } from 'lucide-react';
import { runAWSDiscovery, type ScannedAccount } from '@/api';
import { EmptyState, ErrorBanner } from '@/components/ui';

export default function AccountScans({ accounts, onScanned }: {
  accounts: ScannedAccount[];
  onScanned: () => Promise<void> | void;
}) {
  const [scanning, setScanning] = useState<string | null>(null);
  const [error, setError] = useState('');

  const scan = async (id: string) => {
    setScanning(id);
    setError('');
    try {
      await runAWSDiscovery(id);
      await onScanned();
    } catch (e: any) {
      setError(e.message || 'The scan failed. Try again.');
    } finally {
      setScanning(null);
    }
  };

  return (
    <section className="card overflow-hidden">
      <div className="card-header"><h2 className="section-title">AWS accounts</h2></div>
      {error && <div className="px-5 pt-4"><ErrorBanner message={error} /></div>}
      {accounts.length === 0 ? (
        <EmptyState icon={Cloud} title="No AWS account connected" description="Connect one under Cloud Accounts to see it here." />
      ) : (
        <ul className="divide-y divide-gray-100">
          {accounts.map((a) => (
            <li key={a.id} className="flex flex-wrap items-center justify-between gap-3 px-5 py-3">
              <div className="min-w-0">
                <p className="text-sm font-medium text-gray-800">{a.account_id} <span className="font-normal text-gray-500">· {a.region}</span></p>
                <p className="text-xs text-gray-500">
                  {a.discovered_at ? `Last scan: ${new Date(a.discovered_at).toLocaleString()}` : 'Not scanned yet'}
                </p>
              </div>
              <button onClick={() => scan(a.id)} disabled={scanning !== null} className="btn btn-secondary btn-sm">
                <RefreshCw size={14} className={scanning === a.id ? 'animate-spin' : ''} />
                {scanning === a.id ? 'Scanning…' : a.discovered_at ? 'Scan again' : 'Scan now'}
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
