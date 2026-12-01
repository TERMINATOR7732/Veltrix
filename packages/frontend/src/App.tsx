import React, { useEffect } from 'react';
import { BrowserRouter, Routes, Route, Navigate } from 'react-router-dom';
import { AppShell } from './components/AppShell';
import { CommandCenter } from './pages/CommandCenter';
import { Investigate } from './pages/Investigate';
import { Optimize } from './pages/Optimize';
import { Simulate } from './pages/Simulate';
import { Verify } from './pages/Verify';
import { DataSources } from './pages/DataSources';
import { Settings } from './pages/Settings';
import { Login } from './pages/Login';
import { useAuthStore } from './auth/useAuthStore';

const ProtectedAppShell: React.FC = () => {
  const { isAuthenticated, isRestoring } = useAuthStore();
  if (isRestoring) {
    return (
      <div className="min-h-screen bg-app flex items-center justify-center text-xs text-text-secondary font-mono">
        Verifying operator session...
      </div>
    );
  }
  if (!isAuthenticated) {
    return <Navigate to="/login" replace />;
  }
  return <AppShell />;
};

export const App: React.FC = () => {
  const { isAuthenticated, isDemoMode, restoreSession } = useAuthStore();
  const restoreAttempted = React.useRef(false);

  useEffect(() => {
    if (!isAuthenticated && !isDemoMode && !restoreAttempted.current) {
      restoreAttempted.current = true;
      void restoreSession();
    }
  }, [isAuthenticated, isDemoMode, restoreSession]);

  return (
    <BrowserRouter basename={import.meta.env.BASE_URL}>
      <Routes>
        <Route path="/login" element={<Login />} />
        <Route path="/" element={<ProtectedAppShell />}>
          <Route index element={<CommandCenter />} />
          <Route path="overview" element={<CommandCenter />} />
          <Route path="investigate" element={<Investigate />} />
          <Route path="optimize" element={<Optimize />} />
          <Route path="simulate" element={<Simulate />} />
          <Route path="verify" element={<Verify />} />
          <Route path="datasources" element={<DataSources />} />
          <Route path="settings" element={<Settings />} />
        </Route>
        <Route path="*" element={<Navigate to="/overview" replace />} />
      </Routes>
    </BrowserRouter>
  );
};
