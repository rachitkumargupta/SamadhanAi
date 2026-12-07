import { useState, useEffect } from 'react';
import { AuthProvider } from './context/AuthContext';
import { Header } from './components/Header';
import { LodgeGrievancePage } from './pages/LodgeGrievancePage';
import { GrievanceStatusPage } from './pages/GrievanceStatusPage';
import { StaffPortalPage } from './pages/StaffPortalPage';
import { GrievanceHistoryPage } from './pages/GrievanceHistoryPage';
import type { ComplaintSubmissionRead } from './types';

export function AppContent() {
  const [currentTab, setCurrentTab] = useState<'lodge' | 'status' | 'history' | 'staff'>('lodge');
  const [trackedReference, setTrackedReference] = useState<string>('');
  const [trackingSecret, setTrackingSecret] = useState<string>('');
  const [isDark, setIsDark] = useState<boolean>(false);

  useEffect(() => {
    if (document.documentElement.classList.contains('dark')) {
      setIsDark(true);
    }
  }, []);

  const toggleTheme = () => {
    const nextDark = !isDark;
    setIsDark(nextDark);
    if (nextDark) {
      document.documentElement.classList.add('dark');
    } else {
      document.documentElement.classList.remove('dark');
    }
  };

  const handleComplaintSubmitted = (submission: ComplaintSubmissionRead) => {
    setTrackedReference(submission.public_reference);
    setTrackingSecret(submission.access_secret || '');
    setCurrentTab('status');
  };

  const handleSelectFromHistory = (ref: string, secret: string) => {
    setTrackedReference(ref);
    setTrackingSecret(secret);
    setCurrentTab('status');
  };

  return (
    <div className="min-h-screen flex flex-col bg-[#f8fafc] dark:bg-[#0b1320] text-slate-900 dark:text-slate-100 transition-colors duration-150 antialiased">
      <Header
        currentTab={currentTab}
        onTabChange={(tab) => setCurrentTab(tab as any)}
        isDark={isDark}
        onToggleTheme={toggleTheme}
      />

      <main className="max-w-7xl w-full mx-auto px-6 py-8 flex-1">
        {currentTab === 'lodge' && (
          <LodgeGrievancePage onSubmitted={handleComplaintSubmitted} />
        )}

        {currentTab === 'status' && (
          <GrievanceStatusPage initialReference={trackedReference} initialAccessSecret={trackingSecret} />
        )}

        {currentTab === 'history' && (
          <GrievanceHistoryPage onSelectComplaint={handleSelectFromHistory} />
        )}

        {currentTab === 'staff' && <StaffPortalPage />}
      </main>

      <footer className="bg-slate-200 dark:bg-slate-900 border-t border-slate-300 dark:border-slate-800 text-xs text-slate-600 dark:text-slate-400 py-6 px-6 transition-colors">
        <div className="max-w-7xl mx-auto flex flex-col md:flex-row items-center justify-between gap-4">
          <div>
            <strong>Samadhan AI</strong> • Municipal Public Grievance Redressal System • Hosted by Municipal Data Center
          </div>
          <div className="flex gap-4">
            <a href="#guidelines" className="hover:underline">Portal Guidelines</a>
            <a href="#privacy" className="hover:underline">Privacy Policy</a>
            <a href="#terms" className="hover:underline">Terms of Service</a>
          </div>
        </div>
      </footer>
    </div>
  );
}

export default function App() {
  return (
    <AuthProvider>
      <AppContent />
    </AuthProvider>
  );
}
