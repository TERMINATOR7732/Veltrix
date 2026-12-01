import React, { useEffect, useState } from 'react';
import { WifiOff, RefreshCw } from 'lucide-react';
import { api } from '../api/client';
import { useAuthStore } from '../auth/useAuthStore';

export const OfflineBanner: React.FC = () => {
  const isDemoMode = useAuthStore((state) => state.isDemoMode);
  const [isOffline, setIsOffline] = useState(!navigator.onLine);
  const [isReconnecting, setIsReconnecting] = useState(false);

  useEffect(() => {
    if (isDemoMode) {
      setIsOffline(false);
      return;
    }

    const handleOnline = () => {
      checkConnectivity();
    };
    const handleOffline = () => {
      setIsOffline(true);
    };

    window.addEventListener('online', handleOnline);
    window.addEventListener('offline', handleOffline);

    // Initial check
    checkConnectivity();

    // Periodic connectivity ping every 30 seconds
    const interval = setInterval(checkConnectivity, 30000);

    return () => {
      window.removeEventListener('online', handleOnline);
      window.removeEventListener('offline', handleOffline);
      clearInterval(interval);
    };
  }, [isDemoMode]);

  const checkConnectivity = async () => {
    if (isDemoMode) {
      setIsOffline(false);
      return;
    }
    try {
      await api.ingestion.getHealth();
      setIsOffline(false);
    } catch {
      setIsOffline(true);
    }
  };

  const handleManualRetry = async () => {
    setIsReconnecting(true);
    await checkConnectivity();
    setIsReconnecting(false);
  };

  if (isDemoMode || !isOffline) {
    return null;
  }

  return (
    <div
      role="alert"
      aria-live="assertive"
      className="bg-amber-950/90 border-b border-amber-600/40 text-amber-200 px-4 py-2 text-xs flex items-center justify-between sticky top-0 z-50 backdrop-blur-none"
    >
      <div className="flex items-center gap-2">
        <WifiOff className="w-4 h-4 text-amber-400 shrink-0" aria-hidden="true" />
        <span className="font-semibold">Network Disconnected:</span>
        <span>
          Local daemon is unreachable or network connection was dropped. Unsaved changes are preserved locally.
        </span>
      </div>
      <button
        type="button"
        onClick={handleManualRetry}
        disabled={isReconnecting}
        className="flex items-center gap-1.5 px-2.5 py-1 rounded bg-amber-900/60 hover:bg-amber-800/60 border border-amber-700/50 text-amber-100 font-medium focus-ring transition-colors"
      >
        <RefreshCw className={`w-3.5 h-3.5 ${isReconnecting ? 'animate-spin' : ''}`} aria-hidden="true" />
        <span>{isReconnecting ? 'Reconnecting...' : 'Retry Now'}</span>
      </button>
    </div>
  );
};
