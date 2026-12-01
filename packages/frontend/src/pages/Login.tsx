import React, { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Lock, AlertTriangle, Compass } from 'lucide-react';
import { isStaticPagesHost, useAuthStore } from '../auth/useAuthStore';

export const Login: React.FC = () => {
  const navigate = useNavigate();
  const { login, enterDemoMode } = useAuthStore();
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(false);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (isStaticPagesHost()) {
      setErrorMessage(
        'Local operator authentication requires the self-hosted Veltrix daemon (127.0.0.1:8000). Use "Explore Static Demo Preview" on GitHub Pages.'
      );
      return;
    }
    setIsLoading(true);
    setErrorMessage(null);
    try {
      await login(email, password);
      navigate('/overview');
    } catch (err: any) {
      setErrorMessage(err?.message || 'Authentication failed. Check your credentials.');
    } finally {
      setIsLoading(false);
    }
  };

  const handleDemoMode = () => {
    enterDemoMode();
    navigate('/overview');
  };

  return (
    <div className="min-h-screen bg-app flex flex-col justify-center items-center px-4 font-sans selection:bg-semantic-info/20">
      <div className="w-full max-w-sm space-y-6">
        {/* Branding */}
        <div className="text-center space-y-2">
          <div className="inline-flex items-center justify-center w-12 h-12 rounded-lg bg-surface border border-semantic-info/40 text-semantic-info font-bold text-2xl shadow-xl">
            V
          </div>
          <h1 className="text-2xl font-bold tracking-tight text-text-primary">VELTRIX</h1>
          <p className="text-xs text-text-muted uppercase tracking-widest font-semibold">
            Engineer Efficiency.
          </p>
        </div>

        {/* Login Card */}
        <div className="bg-surface border border-border-subtle rounded-lg p-6 shadow-2xl space-y-4">
          <div className="flex items-center justify-between pb-3 border-b border-border-subtle text-xs">
            <span className="font-semibold text-text-primary">Workstation Authentication</span>
            <span className="text-text-muted font-mono">Argon2id Secure</span>
          </div>

          {errorMessage && (
            <div
              role="alert"
              data-testid="login-error"
              className="p-2.5 rounded bg-red-950/40 border border-red-800/60 text-red-300 text-xs flex items-start gap-2"
            >
              <AlertTriangle className="w-4 h-4 text-red-400 shrink-0 mt-0.5" />
              <span>{errorMessage}</span>
            </div>
          )}

          <form onSubmit={handleSubmit} className="space-y-4 text-xs">
            <div>
              <label htmlFor="operator-email" className="block text-text-secondary mb-1 font-medium">
                Operator Email
              </label>
              <input
                id="operator-email"
                type="email"
                autoComplete="username"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                required
                className="w-full bg-surface-sunken border border-border-subtle rounded px-3 py-2 text-text-primary focus-ring font-mono"
              />
            </div>

            <div>
              <label htmlFor="operator-password" className="block text-text-secondary mb-1 font-medium">
                Passphrase
              </label>
              <input
                id="operator-password"
                type="password"
                autoComplete="current-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                required
                className="w-full bg-surface-sunken border border-border-subtle rounded px-3 py-2 text-text-primary focus-ring font-mono"
              />
            </div>

            <button
              type="submit"
              disabled={isLoading}
              className="w-full py-2.5 px-4 rounded bg-semantic-info/20 hover:bg-semantic-info/30 text-semantic-info border border-semantic-info/40 font-semibold flex items-center justify-center gap-2 focus-ring transition-colors"
            >
              <Lock className="w-4 h-4" />
              <span>{isLoading ? 'Verifying Session...' : 'Authenticate Operator'}</span>
            </button>
          </form>

          <div className="relative my-4">
            <div className="absolute inset-0 flex items-center">
              <div className="w-full border-t border-border-subtle" />
            </div>
            <div className="relative flex justify-center text-[10px] uppercase">
              <span className="bg-surface px-2 text-text-muted font-mono">Or Preview Workstation</span>
            </div>
          </div>

          <button
            type="button"
            onClick={handleDemoMode}
            className="w-full py-2.5 px-4 rounded bg-cyan-950/40 hover:bg-cyan-900/50 text-cyan-300 border border-cyan-800/60 font-semibold flex items-center justify-center gap-2 focus-ring transition-colors text-xs"
          >
            <Compass className="w-4 h-4 text-cyan-400" />
            <span>Explore Static Demo Preview (No Backend Required)</span>
          </button>
        </div>

        {/* Legal notice */}
        <p className="text-[11px] text-center text-text-muted leading-relaxed">
          Local-First IBM Cloud FinOps Intelligence. Self-hosted single-tenant appliance runtime.
        </p>
      </div>
    </div>
  );
};
