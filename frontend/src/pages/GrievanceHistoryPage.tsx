import React, { useState } from 'react';
import { KeyRound, Search } from 'lucide-react';

interface GrievanceHistoryPageProps {
  onSelectComplaint: (reference: string, accessSecret: string) => void;
}

export const GrievanceHistoryPage: React.FC<GrievanceHistoryPageProps> = ({ onSelectComplaint }) => {
  const [reference, setReference] = useState('');
  const [accessSecret, setAccessSecret] = useState('');
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = (event: React.FormEvent) => {
    event.preventDefault();
    if (!reference.trim() || !accessSecret.trim()) {
      setError('Enter both the complaint reference and its access secret.');
      return;
    }
    setError(null);
    onSelectComplaint(reference.trim(), accessSecret.trim());
  };

  return (
    <section className="max-w-2xl mx-auto bg-white dark:bg-slate-900 border border-slate-300 dark:border-slate-700 shadow-sm">
      <div className="bg-slate-100 dark:bg-slate-800 px-6 py-4 border-b border-slate-300 dark:border-slate-700">
        <h2 className="text-sm font-bold uppercase tracking-wider">Track a complaint</h2>
        <p className="text-xs text-slate-600 dark:text-slate-400 mt-1">
          Anonymous reports are not tied to an account. Use the reference and secret provided when you submitted the complaint.
        </p>
      </div>
      <form onSubmit={handleSubmit} className="p-6 space-y-4">
        <label className="block text-xs font-semibold">
          Complaint reference
          <input
            value={reference}
            onChange={(event) => setReference(event.target.value)}
            autoComplete="off"
            className="mt-1 w-full bg-slate-50 dark:bg-slate-800 border border-slate-400 dark:border-slate-600 px-3 py-2 font-mono"
            placeholder="SAM-…"
          />
        </label>
        <label className="block text-xs font-semibold">
          One-time access secret
          <input
            type="password"
            value={accessSecret}
            onChange={(event) => setAccessSecret(event.target.value)}
            autoComplete="off"
            spellCheck={false}
            className="mt-1 w-full bg-slate-50 dark:bg-slate-800 border border-slate-400 dark:border-slate-600 px-3 py-2 font-mono"
            placeholder="Paste the secret saved after submission"
          />
        </label>
        {error && <p role="alert" className="text-xs text-rose-700">{error}</p>}
        <button type="submit" className="inline-flex items-center gap-2 px-4 py-2 bg-blue-800 hover:bg-blue-900 text-white text-xs font-bold">
          <Search className="w-4 h-4" />
          Open complaint
        </button>
        <p className="flex items-start gap-2 text-[11px] text-slate-500">
          <KeyRound className="w-4 h-4 shrink-0" />
          The secret is sent in a request header and is not saved in browser storage. Anyone with both values can access this complaint.
        </p>
      </form>
    </section>
  );
};
