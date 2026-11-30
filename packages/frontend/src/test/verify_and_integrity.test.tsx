import React from 'react';
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { BrowserRouter } from 'react-router-dom';
import { Verify } from '../pages/Verify';
import { CommandCenter } from '../pages/CommandCenter';
import { api } from '../api/client';

describe('MS-11 Financial UI Integrity & Evidence Traceability', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('Verify displays explicit error state instead of empty state when API fails', async () => {
    vi.spyOn(api.savings, 'listVerifications').mockRejectedValue(new Error('Control plane unreachable'));
    vi.spyOn(api.savings, 'listLedgerEvents').mockRejectedValue(new Error('Ledger offline'));

    render(
      <BrowserRouter>
        <Verify />
      </BrowserRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('verifications-error')).toBeInTheDocument();
    });
    expect(screen.getByText(/Control plane unreachable/i)).toBeInTheDocument();
    expect(screen.queryByTestId('verifications-empty-state')).toBeNull();
  });

  it('Verify differentiates empty state, synthetic vs production badges, bridge conservation, and fails closed on audit/checkpoint errors', async () => {
    vi.spyOn(api.savings, 'listVerifications').mockResolvedValue([
      {
        id: 'verif-prod-101',
        organization_id: 'org-1',
        recommendation_id: 'rec-101',
        verification_status: 'VERIFIED',
        evidence_grade: 'G-01',
        savings_classification: 'VERIFIED',
        primary_attribution_method: 'SYNTHETIC_CONTROL',
        currency: 'USD',
        counterfactual_spend_micros: 200_000_000,
        observed_spend_micros: 120_000_000,
        gross_efficiency_savings_micros: 80_000_000,
        verified_cash_savings_micros: 80_000_000,
        cost_avoidance_micros: 10_000_000,
        economic_roi_12m_percent: 250,
        all_guardrails_passed: true,
        manifest_sha256: 'abc123',
        is_synthetic: false,
        created_at: '2026-11-10T12:00:00Z',
      },
      {
        id: 'verif-synth-102',
        organization_id: 'org-1',
        recommendation_id: 'rec-102',
        verification_status: 'INSUFFICIENT_EVIDENCE',
        evidence_grade: 'G-05',
        savings_classification: 'ESTIMATED',
        primary_attribution_method: 'SYNTHETIC_CONTROL',
        currency: 'USD',
        counterfactual_spend_micros: 0,
        observed_spend_micros: 50_000_000,
        gross_efficiency_savings_micros: 0,
        verified_cash_savings_micros: 0,
        cost_avoidance_micros: 0,
        economic_roi_12m_percent: 0,
        all_guardrails_passed: false,
        manifest_sha256: 'def456',
        is_synthetic: true,
        created_at: '2026-11-10T13:00:00Z',
      },
    ]);
    vi.spyOn(api.savings, 'getBridge').mockResolvedValue({
      baseline_spend_micros: 200_000_000,
      workload_volume_variance_micros: 0,
      workload_mix_variance_micros: 0,
      vendor_rate_variance_micros: 0,
      fx_variance_micros: 0,
      commitment_lock_variance_micros: 0,
      vendor_credits_variance_micros: 0,
      statutory_taxes_variance_micros: 0,
      support_charges_variance_micros: 0,
      shared_transit_variance_micros: 0,
      persistent_storage_variance_micros: 0,
      persistent_ip_variance_micros: 0,
      migration_overlap_variance_micros: 0,
      implementation_cost_variance_micros: 0,
      restated_billing_variance_micros: 0,
      attributed_efficiency_savings_micros: 80_000_000,
      final_observed_spend_micros: 120_000_000,
      reconciliation_remainder_micros: 0,
      is_fully_conserved: true,
    });
    vi.spyOn(api.savings, 'listLedgerEvents').mockResolvedValue([
      {
        ledger_sequence: 1,
        organization_id: 'org-1',
        event_id: 'evt-1',
        event_type: 'SAVINGS_VERIFIED',
        occurred_at_utc: '2026-11-10T12:00:00Z',
        canonical_payload_hash: 'aaaa1111bbbb2222cccc3333dddd4444eeee5555ffff66660000111122223333',
        previous_event_hash: '0000000000000000000000000000000000000000000000000000000000000000',
        current_event_hash: '9999888877776666555544443333222211110000aaaabbbbccccddddeeeeffff',
        hash_algorithm: 'SHA-256',
        is_synthetic: false,
      },
    ]);
    vi.spyOn(api.savings, 'verifyLedger').mockRejectedValue(new Error('Audit verification denied'));
    vi.spyOn(api.savings, 'createCheckpoint').mockRejectedValue(new Error('Ed25519 key unavailable'));

    render(
      <BrowserRouter>
        <Verify />
      </BrowserRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('badge-production')).toBeInTheDocument();
    });
    expect(screen.getByTestId('badge-synthetic')).toBeInTheDocument();
    expect(screen.getByText('INSUFFICIENT_EVIDENCE')).toBeInTheDocument();
    expect(screen.getByText(/Unverified \/ Gated Claim/i)).toBeInTheDocument();

    // Switch to Bridge tab and verify conservation badge and all variance rows
    fireEvent.click(screen.getByRole('button', { name: /16-Component Financial Bridge/i }));
    await waitFor(() => {
      expect(screen.getByTestId('bridge-conservation-badge')).toBeInTheDocument();
    });
    expect(screen.getByText(/Statutory Taxes Variance/i)).toBeInTheDocument();
    expect(screen.getByText(/Restated Billing Variance/i)).toBeInTheDocument();

    // Switch to Ledger tab and ensure failures are NOT replaced with fake valid results
    fireEvent.click(screen.getByRole('button', { name: /Ledger Hash Chain/i }));
    fireEvent.click(screen.getByRole('button', { name: /Replay Audit Chain/i }));
    await waitFor(() => {
      expect(screen.getByTestId('audit-error-banner')).toBeInTheDocument();
    });
    expect(screen.queryByTestId('audit-result-banner')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: /Create Signed Checkpoint/i }));
    await waitFor(() => {
      expect(screen.getByTestId('checkpoint-error-banner')).toBeInTheDocument();
    });
    expect(screen.queryByText(/9a8b7c6d/i)).toBeNull();
  });

  it('CommandCenter never fabricates KPI numbers ($56.00 or $140,364.40) on API failure', async () => {
    vi.spyOn(api.analytics, 'getKPIs').mockRejectedValue(new Error('Backend unreachable'));
    vi.spyOn(api.analytics, 'getDailySpend').mockRejectedValue(new Error('No telemetry'));
    vi.spyOn(api.analytics, 'getAnomalies').mockRejectedValue(new Error('No anomalies'));
    vi.spyOn(api.savings, 'listLedgerEvents').mockRejectedValue(new Error('No ledger'));

    render(
      <BrowserRouter>
        <CommandCenter />
      </BrowserRouter>
    );

    await waitFor(() => {
      expect(screen.getByText(/Backend unreachable/i)).toBeInTheDocument();
    });

    expect(screen.queryByText(/\$56\.00/)).toBeNull();
    expect(screen.queryByText(/\$140,364\.40/)).toBeNull();
    expect(screen.queryByText(/\$256,960\.00/)).toBeNull();
  });
});
