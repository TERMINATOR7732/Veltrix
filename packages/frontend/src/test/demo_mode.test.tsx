import React from 'react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter, Routes, Route } from 'react-router-dom';
import { App } from '../App';
import { AppShell } from '../components/AppShell';
import { CommandCenter } from '../pages/CommandCenter';
import { Investigate } from '../pages/Investigate';
import { Optimize } from '../pages/Optimize';
import { Simulate } from '../pages/Simulate';
import { Verify } from '../pages/Verify';
import { DataSources } from '../pages/DataSources';
import { Settings } from '../pages/Settings';
import { useAuthStore } from '../auth/useAuthStore';
import { api, apiClient, isDemoModeActive } from '../api/client';

describe('GitHub Pages Static Demo Preview Regression Suite', () => {
  let getSpy: ReturnType<typeof vi.spyOn>;
  let postSpy: ReturnType<typeof vi.spyOn>;
  let requestSpy: ReturnType<typeof vi.spyOn>;

  beforeEach(() => {
    window.sessionStorage.clear();
    useAuthStore.getState().logout();
    getSpy = vi.spyOn(apiClient, 'get');
    postSpy = vi.spyOn(apiClient, 'post');
    requestSpy = vi.spyOn(apiClient, 'request');
  });

  afterEach(() => {
    useAuthStore.getState().logout();
    window.sessionStorage.clear();
    vi.restoreAllMocks();
  });

  it('enters Static Demo Preview from Login, renders overview cleanly, makes zero backend API requests, and exits cleanly', async () => {
    window.history.pushState({}, '', '/');

    render(<App />);

    // Wait for Login screen to appear
    const demoBtn = await screen.findByRole('button', {
      name: /Explore Static Demo Preview \(No Backend Required\)/i,
    });
    expect(demoBtn).toBeInTheDocument();

    // Clear initial local-mode session check before entering Static Demo Preview
    getSpy.mockClear();
    postSpy.mockClear();
    requestSpy.mockClear();

    // Enter Demo Mode
    fireEvent.click(demoBtn);

    // Overview (Command Center) renders with demo labels and consistent demo fixtures
    await waitFor(() => {
      expect(screen.getByTestId('static-demo-banner')).toBeInTheDocument();
      expect(screen.getByText(/\$40,000\.00/)).toBeInTheDocument();
    });

    expect(isDemoModeActive()).toBe(true);
    expect(screen.getByText(/Demo Preview Mode/i)).toBeInTheDocument();
    expect(screen.getByText(/Acme Demo FinOps Corp \[DEMO DATA\]/i)).toBeInTheDocument();
    expect(screen.getByText(/DEMO \(UNVERIFIED\)/i)).toBeInTheDocument();
    expect(screen.getByText(/Simulated Demo Opportunity: \$1,480\.00/i)).toBeInTheDocument();

    // Must NOT show 404 error banner
    expect(screen.queryByText(/Request failed with status code 404/i)).toBeNull();

    // Navigate to every route inside the demo shell
    fireEvent.click(screen.getByRole('link', { name: /Investigate/i }));
    await waitFor(() => {
      expect(screen.getByText(/Cost & Anomaly Investigation/i)).toBeInTheDocument();
      expect(screen.getByText(/Demo Compute Virtual Servers \[DEMO\]/i)).toBeInTheDocument();
    });
    expect(screen.queryByTestId('investigate-error')).toBeNull();

    fireEvent.click(screen.getByRole('link', { name: /Optimize/i }));
    await waitFor(() => {
      expect(screen.getByText(/Optimization Opportunities/i)).toBeInTheDocument();
      expect(screen.getByText(/demo-app-api-node-01 \[DEMO\]/i)).toBeInTheDocument();
    });
    expect(screen.queryByTestId('optimize-error')).toBeNull();

    fireEvent.click(screen.getByRole('link', { name: /Simulate/i }));
    await waitFor(() => {
      expect(screen.getByText(/What-If & Bin-Packing Sandbox/i)).toBeInTheDocument();
    });
    fireEvent.click(screen.getByTestId('simulate-run-btn'));
    await waitFor(() => {
      expect(screen.getByText(/Projected Monthly Savings/i)).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole('link', { name: /Verify/i }));
    await waitFor(() => {
      expect(screen.getByText(/Causal Verification & Cryptographic Ledger/i)).toBeInTheDocument();
      expect(screen.getByText(/DEMO FIXTURES — NOT VERIFIED CASH/i)).toBeInTheDocument();
    });
    expect(screen.queryByTestId('verifications-error')).toBeNull();
    // Clicking backend-only ledger actions explains local daemon requirement without throwing 404
    fireEvent.click(screen.getByRole('button', { name: /Ledger Hash Chain/i }));
    fireEvent.click(screen.getByRole('button', { name: /Replay Audit Chain/i }));
    await waitFor(() => {
      expect(screen.getByTestId('verify-demo-backend-notice')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole('link', { name: /Data Sources/i }));
    await waitFor(() => {
      expect(screen.getByText(/Data Sources & Ingestion/i)).toBeInTheDocument();
      expect(screen.getByText(/DEMO MODE \(LOCAL DAEMON REQUIRED\)/i)).toBeInTheDocument();
      expect(screen.getByText(/demo_fictional_focus_1_2_sample\.csv \[DEMO\]/i)).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole('link', { name: /Settings/i }));
    await waitFor(() => {
      expect(screen.getByText(/Appliance Settings & Diagnostics/i)).toBeInTheDocument();
      expect(screen.getByText(/STATIC DEMO \(NO DAEMON\)/i)).toBeInTheDocument();
    });

    // Open Product Tour from header and advance step
    fireEvent.click(screen.getByRole('button', { name: /Start guided product tour/i }));
    await waitFor(() => {
      expect(screen.getByText(/Veltrix Guided Product Tour/i)).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole('button', { name: /Next Step/i }));
    await waitFor(() => {
      expect(screen.getByText(/Step 2 of 6/i)).toBeInTheDocument();
    });
    fireEvent.click(screen.getByLabelText(/Close product tour/i));

    // Exit Demo Mode and return to Login entry screen
    fireEvent.click(screen.getByTestId('exit-demo-btn'));
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /Authenticate Operator/i })).toBeInTheDocument();
    });
    expect(useAuthStore.getState().isDemoMode).toBe(false);
    expect(useAuthStore.getState().isAuthenticated).toBe(false);

    // Zero backend HTTP requests across the entire demo journey
    expect(getSpy).not.toHaveBeenCalled();
    expect(postSpy).not.toHaveBeenCalled();
    expect(requestSpy).not.toHaveBeenCalled();
  });

  it('persists demo mode across route refresh via sessionStorage and skips /api/v1/auth/me', async () => {
    useAuthStore.getState().enterDemoMode();
    expect(window.sessionStorage.getItem('veltrix_demo_mode')).toBe('true');

    // Simulate store reset before restoreSession (as if reloading a deep-linked route)
    useAuthStore.setState({
      isAuthenticated: false,
      isRestoring: false,
      isDemoMode: false,
      user: null,
      activeOrg: null,
      organizations: [],
    });

    await useAuthStore.getState().restoreSession();

    expect(useAuthStore.getState().isAuthenticated).toBe(true);
    expect(useAuthStore.getState().isDemoMode).toBe(true);
    expect(getSpy).not.toHaveBeenCalled();
  });

  it('preserves real API calls in normal local authenticated mode (isDemoMode === false)', async () => {
    getSpy.mockResolvedValue({
      data: {
        mtd_spend: '1000.00',
        monthly_run_rate_projected: '2000.00',
        verified_cash_savings_micros: 50000000,
        cost_avoidance_micros: 0,
        reporting_currency: 'USD',
      },
    } as any);

    useAuthStore.setState({
      isAuthenticated: true,
      isDemoMode: false,
      activeOrg: { id: 'org-real-001', name: 'Real Org', slug: 'real-org', base_currency: 'USD' },
    });

    const kpi = await api.analytics.getKPIs('org-real-001');
    expect(getSpy).toHaveBeenCalledWith('/api/v1/organizations/org-real-001/analytics/kpi');
    expect(kpi.verified_cash_savings_micros).toBe(50000000);
  });

  it('renders all individual demo pages cleanly with zero API requests when isDemoMode is true', async () => {
    useAuthStore.getState().enterDemoMode();

    render(
      <MemoryRouter initialEntries={['/overview']}>
        <Routes>
          <Route path="/" element={<AppShell />}>
            <Route path="overview" element={<CommandCenter />} />
            <Route path="investigate" element={<Investigate />} />
            <Route path="optimize" element={<Optimize />} />
            <Route path="simulate" element={<Simulate />} />
            <Route path="verify" element={<Verify />} />
            <Route path="datasources" element={<DataSources />} />
            <Route path="settings" element={<Settings />} />
          </Route>
        </Routes>
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByText(/14-Day Spend Velocity & Intervention Timeline/i)).toBeInTheDocument();
    });
    expect(getSpy).not.toHaveBeenCalled();
    expect(postSpy).not.toHaveBeenCalled();
  });

  it('blocks direct apiClient requests at the interceptor layer while in demo mode', async () => {
    useAuthStore.getState().enterDemoMode();
    await expect(apiClient.get('/api/v1/organizations')).rejects.toThrow(
      /Static Demo Preview Mode: backend API requests are disabled/i
    );
  });
});
