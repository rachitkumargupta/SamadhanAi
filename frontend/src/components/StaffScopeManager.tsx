import { useState, type FormEvent } from 'react';
import { api } from '../api/client';

interface StaffScope {
  scope_id: string;
  scope_type: 'jurisdiction' | 'ward' | 'department';
  jurisdiction_id: string;
  ward_id?: string | null;
  department_id?: string | null;
}

interface StaffScopeManagerProps {
  staffId: string;
  scopes: StaffScope[];
  onChanged: () => void;
}

const initialScope = JSON.stringify({
  scope_type: 'jurisdiction',
  jurisdiction_id: 'SAMADHAN-DEMO-MUNICIPALITY',
}, null, 2);

export function StaffScopeManager({ staffId, scopes, onChanged }: StaffScopeManagerProps) {
  const [scopeJson, setScopeJson] = useState(initialScope);
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const addScope = async (event: FormEvent) => {
    event.preventDefault();
    setError('');
    let scope: Record<string, unknown>;
    try {
      scope = JSON.parse(scopeJson) as Record<string, unknown>;
    } catch {
      setError('Enter a valid JSON scope object.');
      return;
    }

    setBusy(true);
    try {
      await api.addStaffScope(staffId, scope, reason.trim());
      setReason('');
      onChanged();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'The scope could not be added.');
    } finally {
      setBusy(false);
    }
  };

  const removeScope = async (scope: StaffScope) => {
    const why = window.prompt(`Reason for removing ${scope.scope_type} scope`);
    if (!why?.trim()) return;
    setError('');
    setBusy(true);
    try {
      await api.revokeStaffScope(staffId, scope.scope_id, why.trim());
      onChanged();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'The scope could not be removed.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mt-3 space-y-3 border-t pt-3">
      <p className="text-xs font-semibold">Resource scopes</p>
      <ul className="space-y-1 text-xs">
        {scopes.map((scope) => (
          <li key={scope.scope_id} className="flex flex-wrap items-center justify-between gap-2">
            <span>
              {scope.scope_type}: {scope.jurisdiction_id}
              {scope.ward_id ? ` / ${scope.ward_id}` : ''}
              {scope.department_id ? ` / ${scope.department_id}` : ''}
            </span>
            <button
              type="button"
              className="underline"
              disabled={busy}
              onClick={() => void removeScope(scope)}
            >
              Remove scope
            </button>
          </li>
        ))}
        {!scopes.length && <li className="text-slate-500">No resource scopes assigned.</li>}
      </ul>
      <form onSubmit={(event) => void addScope(event)} className="grid gap-2 md:grid-cols-2">
        <label className="text-xs">
          Scope JSON
          <textarea
            className="mt-1 h-24 w-full rounded border p-2 font-mono text-xs"
            value={scopeJson}
            onChange={(event) => setScopeJson(event.target.value)}
            required
          />
        </label>
        <div className="space-y-2">
          <label className="block text-xs">
            Reason
            <input
              className="mt-1 w-full rounded border p-2"
              value={reason}
              onChange={(event) => setReason(event.target.value)}
              maxLength={500}
              required
            />
          </label>
          <button className="rounded border px-3 py-2 text-xs" disabled={busy || !reason.trim()}>
            Add scope
          </button>
        </div>
      </form>
      {error && <p role="alert" className="text-xs text-red-700">{error}</p>}
    </div>
  );
}
