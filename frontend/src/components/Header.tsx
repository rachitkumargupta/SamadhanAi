import React from 'react';
import { useAuth } from '../context/AuthContext';
import { Moon, Sun } from 'lucide-react';

interface HeaderProps {
  currentTab: string;
  onTabChange: (tab: string) => void;
  isDark: boolean;
  onToggleTheme: () => void;
}

export const Header: React.FC<HeaderProps> = ({
  currentTab,
  onTabChange,
  isDark,
  onToggleTheme,
}) => {
  const { session } = useAuth();

  return (
    <>
      {/* Top Official Accessibility & Status Bar */}
      <div className="bg-slate-100 dark:bg-slate-900 border-b border-slate-300 dark:border-slate-800 text-xs text-slate-600 dark:text-slate-400 px-6 py-1.5 transition-colors">
        <div className="max-w-7xl mx-auto flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <span className="font-bold text-slate-800 dark:text-slate-200">CIVIC GRIEVANCE REDRESSAL SYSTEM</span>
            <span>•</span>
            <span>MUNICIPAL CORPORATION</span>
          </div>

          <div className="flex items-center gap-4">
            <span className="text-xs">{session ? 'Staff session active' : 'Citizen access'}</span>

            {/* Dark / Light Mode Toggle */}
            <button
              onClick={onToggleTheme}
              className="font-semibold text-slate-700 dark:text-slate-300 hover:underline flex items-center gap-1"
              title="Toggle theme"
            >
              {isDark ? (
                <>
                  <Sun className="w-3.5 h-3.5 text-amber-400" />
                  <span>Light Mode</span>
                </>
              ) : (
                <>
                  <Moon className="w-3.5 h-3.5 text-slate-600" />
                  <span>Dark Mode</span>
                </>
              )}
            </button>
          </div>
        </div>
      </div>

      {/* Main Gov Header Banner */}
      <header className="bg-[#0b2545] text-white shadow-md border-b-4 border-amber-500">
        <div className="max-w-7xl mx-auto px-6 py-4 flex flex-col md:flex-row md:items-center justify-between gap-4">
          <div className="flex items-center gap-4">
            <div className="w-12 h-12 border-2 border-amber-400/50 rounded bg-white/10 flex items-center justify-center font-bold text-2xl text-amber-300 shrink-0">
              🏛️
            </div>
            <div>
              <h1 className="text-2xl font-bold tracking-tight text-white leading-tight">Samadhan AI</h1>
              <p className="text-xs text-slate-300 tracking-wider uppercase mt-0.5">
                Integrated Citizen Grievance Redressal & Resolution Platform
              </p>
            </div>
          </div>

          <button onClick={() => onTabChange('staff')} className="rounded border border-white/40 px-3 py-2 text-sm">{session ? 'Staff workspace' : 'Staff sign-in'}</button>
        </div>
      </header>

      {/* Navigation Tabs */}
      <nav className="bg-[#134074] text-white text-xs font-semibold border-b border-slate-300 dark:border-slate-800 shadow-sm">
        <div className="max-w-7xl mx-auto px-6 flex flex-wrap">
          <button
            onClick={() => onTabChange('lodge')}
            className={`px-6 py-3 border-b-2 transition ${
              currentTab === 'lodge'
                ? 'border-amber-400 bg-black/20 font-bold text-amber-300'
                : 'border-transparent hover:bg-black/10 text-white'
            }`}
          >
            Lodge Grievance
          </button>
          <button
            onClick={() => onTabChange('status')}
            className={`px-6 py-3 border-b-2 transition ${
              currentTab === 'status'
                ? 'border-amber-400 bg-black/20 font-bold text-amber-300'
                : 'border-transparent hover:bg-black/10 text-white'
            }`}
          >
            View Grievance Status
          </button>
          <button
            onClick={() => onTabChange('history')}
            className={`px-6 py-3 border-b-2 transition ${
              currentTab === 'history'
                ? 'border-amber-400 bg-black/20 font-bold text-amber-300'
                : 'border-transparent hover:bg-black/10 text-white'
            }`}
          >
            Track with Access Secret
          </button>
        </div>
      </nav>
    </>
  );
};
