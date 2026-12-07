import React, { createContext, useContext, useEffect, useMemo, useState } from 'react';
import { createClient, type Session, type SupabaseClient } from '@supabase/supabase-js';
import { api } from '../api/client';

export interface StaffProfile {
  staff_id: string;
  role: string;
  capabilities: string[];
  scopes: Array<{ scope_type: string; jurisdiction_id: string; ward_id?: string | null; department_id?: string | null }>;
}
interface AuthContextType {
  session: Session | null;
  profile: StaffProfile | null;
  loading: boolean;
  error: string;
  configured: boolean;
  signIn: (email: string, password: string) => Promise<void>;
  signOut: () => Promise<void>;
  checkBackend: () => Promise<void>;
  backendAlive: boolean;
}
const AuthContext = createContext<AuthContextType | undefined>(undefined);

function makeSupabase(): SupabaseClient | null {
  const url = import.meta.env.VITE_SUPABASE_URL as string | undefined;
  const key = import.meta.env.VITE_SUPABASE_ANON_KEY as string | undefined;
  if (!url || !key) return null;
  return createClient(url, key, { auth: { persistSession: false, autoRefreshToken: true, detectSessionInUrl: true } });
}
const supabase = makeSupabase();

export const AuthProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [session, setSession] = useState<Session | null>(null);
  const [profile, setProfile] = useState<StaffProfile | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [backendAlive, setBackendAlive] = useState(false);

  const checkBackend = async () => setBackendAlive(await api.checkHealth());
  const loadProfile = async (next: Session | null) => {
    setSession(next);
    api.setToken(next?.access_token || '');
    setProfile(null);
    if (!next) return;
    try { setProfile(await api.getStaffProfile() as StaffProfile); }
    catch (e) { setError(e instanceof Error ? e.message : 'Staff access could not be verified.'); }
  };
  useEffect(() => {
    let mounted = true;
    void checkBackend();
    if (!supabase) { setLoading(false); return; }
    void supabase.auth.getSession().then(({ data }) => { if (mounted) void loadProfile(data.session); });
    const { data: listener } = supabase.auth.onAuthStateChange((_event, next) => {
      if (mounted) void loadProfile(next);
    });
    setLoading(false);
    return () => { mounted = false; listener.subscription.unsubscribe(); };
  }, []);

  const signIn = async (email: string, password: string) => {
    if (!supabase) throw new Error('Staff sign-in is not configured. Set the Supabase frontend environment variables.');
    setError('');
    const { data, error: authError } = await supabase.auth.signInWithPassword({ email, password });
    if (authError) throw new Error(authError.message);
    await loadProfile(data.session);
  };
  const signOut = async () => {
    if (supabase) await supabase.auth.signOut();
    setSession(null); setProfile(null); api.setToken(''); setError('');
  };
  const value = useMemo(() => ({ session, profile, loading, error, configured: Boolean(supabase), signIn, signOut, checkBackend, backendAlive }), [session, profile, loading, error, backendAlive]);
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
};
export const useAuth = () => {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error('useAuth must be used within an AuthProvider');
  return ctx;
};
