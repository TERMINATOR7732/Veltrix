import React from 'react';
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { BrowserRouter } from 'react-router-dom';
import { Investigate } from '../pages/Investigate';
import { Optimize } from '../pages/Optimize';
import { DataSources } from '../pages/DataSources';
import { useAuthStore } from '../auth/useAuthStore';
import { api } from '../api/client';

describe('RC-04.1 Frontend Data Integrity & Fail-Closed Boundaries', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('Investigate page fails closed on API rejection: renders error banner and zero illustrative mock data', async () => {
    vi.spyOn(api.analytics, 'getServiceSpend').mockRejectedValue(new Error('Connection refused by analytical backend.'));
    vi.spyOn(api.analytics, 'getAnomalies').mockRejectedValue(new Error('Connection refused.'));
    vi.spyOn(api.analytics, 'getForecast').mockRejectedValue(new Error('Connection refused.'));

    useAuthStore.setState({
      activeOrg: { id: 'org-test-123', name: 'Test Org', slug: 'test-org', base_currency: 'USD' },
    });

    render(
      <BrowserRouter>
        <Investigate />
      </BrowserRouter>
    );

    // Fail-closed banner must be rendered
    await waitFor(() => {
      expect(screen.getByTestId('investigate-error')).toBeInTheDocument();
      expect(screen.getByTestId('investigate-error')).toHaveTextContent(/Analytics unavailable/i);
    });

    // Illustrative fake data MUST NOT appear in the DOM
    expect(screen.queryByText(/124,500/)).toBeNull();
    expect(screen.queryByText(/Virtual Servers for VPC/i)).toBeNull();
    expect(screen.queryByText(/anom-us-south-transit-01/i)).toBeNull();
  });

  it('Investigate page displays explicit empty state when backend returns no spend data', async () => {
    vi.spyOn(api.analytics, 'getServiceSpend').mockResolvedValue([]);
    vi.spyOn(api.analytics, 'getAnomalies').mockResolvedValue([]);
    vi.spyOn(api.analytics, 'getForecast').mockResolvedValue(null as any);

    render(
      <BrowserRouter>
        <Investigate />
      </BrowserRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('investigate-empty')).toBeInTheDocument();
      expect(screen.getByTestId('investigate-empty')).toHaveTextContent(/No spend data available for this organization/i);
    });

    expect(screen.queryByText(/124,500/)).toBeNull();
  });

  it('Optimize page fails closed on API rejection: renders error banner and zero fake recommendations', async () => {
    vi.spyOn(api.resources, 'getRecommendations').mockRejectedValue(new Error('Resource service unavailable.'));
    vi.spyOn(api.resources, 'list').mockRejectedValue(new Error('Resource service unavailable.'));
    vi.spyOn(api.resources, 'getOrphans').mockRejectedValue(new Error('Resource service unavailable.'));

    render(
      <BrowserRouter>
        <Optimize />
      </BrowserRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('optimize-error')).toBeInTheDocument();
      expect(screen.getByTestId('optimize-error')).toHaveTextContent(/Optimization data unavailable/i);
    });

    // Illustrative mock recommendations MUST NOT appear in DOM
    expect(screen.queryByText(/prod-api-gateway-vsi-01/i)).toBeNull();
    expect(screen.queryByText(/vol-legacy-db-backup-tier3/i)).toBeNull();
    expect(screen.queryByText(/fra02-analytics-iks-pool/i)).toBeNull();
  });

  it('DataSources page sets connection status dynamically based on backend check', async () => {
    // If listAccounts fails or returns empty, status must not be unconditionally "CONNECTED"
    vi.spyOn(api.sources, 'listAccounts').mockRejectedValue(new Error('Accounts offline'));
    vi.spyOn(api.ingestion, 'listJobs').mockResolvedValue([]);

    render(
      <BrowserRouter>
        <DataSources />
      </BrowserRouter>
    );

    await waitFor(() => {
      expect(screen.queryByText(/CONNECTED/)).toBeNull();
      expect(screen.getByText(/UNREACHABLE/)).toBeInTheDocument();
    });
  });
});
