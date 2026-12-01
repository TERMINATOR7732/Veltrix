import React, { useEffect, useState } from 'react';
import {
  ShieldCheck,
  CheckCircle,
  AlertTriangle,
  GitCommit,
  Key,
  Download,
  RefreshCw,
  FileText,
  Lock,
  Layers,
  ArrowRight,
  Info,
} from 'lucide-react';
import { StatusBadge } from '../components/StatusBadge';
import { useAuthStore } from '../auth/useAuthStore';
import { api } from '../api/client';
import { formatCurrency, formatMicros, formatIsoDate } from '../utils/formatters';
import {
  FinancialBridge,
  LedgerCheckpoint,
  LedgerEvent,
  LedgerReplayAuditResult,
  SavingsVerification,
} from '../types';

export const Verify: React.FC = () => {
  const { activeOrg, isDemoMode } = useAuthStore();
  const orgId = activeOrg?.id || '9d69fedf-aef6-4f16-8367-b2768ce0de39';

  const [activeTab, setActiveTab] = useState<'verification' | 'bridge' | 'ledger'>('verification');
  const [verifications, setVerifications] = useState<SavingsVerification[]>([]);
  const [selectedVerificationId, setSelectedVerificationId] = useState<string | null>(null);
  const [bridge, setBridge] = useState<FinancialBridge | null>(null);
  const [ledgerEvents, setLedgerEvents] = useState<LedgerEvent[]>([]);
  const [auditResult, setAuditResult] = useState<LedgerReplayAuditResult | null>(null);
  const [checkpoint, setCheckpoint] = useState<LedgerCheckpoint | null>(null);
  const [isAuditing, setIsAuditing] = useState(false);
  const [isCreatingCheckpoint, setIsCreatingCheckpoint] = useState(false);
  const [isLoading, setIsLoading] = useState(true);
  const [fetchError, setFetchError] = useState<string | null>(null);
  const [bridgeError, setBridgeError] = useState<string | null>(null);
  const [ledgerError, setLedgerError] = useState<string | null>(null);
  const [auditError, setAuditError] = useState<string | null>(null);
  const [checkpointError, setCheckpointError] = useState<string | null>(null);
  const [demoBackendNotice, setDemoBackendNotice] = useState<string | null>(null);

  const loadBridgeForVerification = async (targetOrgId: string, verificationId: string) => {
    setBridgeError(null);
    try {
      const bridgeData = await api.savings.getBridge(targetOrgId, verificationId);
      setBridge(bridgeData);
    } catch (err: unknown) {
      setBridge(null);
      const msg = err instanceof Error ? err.message : 'Failed to load financial bridge.';
      if (!msg.toLowerCase().includes('not found')) {
        setBridgeError(msg);
      }
    }
  };

  const fetchVerificationData = async () => {
    setIsLoading(true);
    setFetchError(null);
    setBridgeError(null);
    setLedgerError(null);
    setAuditResult(null);
    setAuditError(null);
    setCheckpoint(null);
    setCheckpointError(null);
    try {
      const [verifRes, ledgerRes] = await Promise.allSettled([
        api.savings.listVerifications(orgId),
        api.savings.listLedgerEvents(orgId),
      ]);

      if (verifRes.status === 'fulfilled') {
        setVerifications(verifRes.value);
        if (verifRes.value.length > 0) {
          const initialId = verifRes.value[0].id;
          setSelectedVerificationId(initialId);
          await loadBridgeForVerification(orgId, initialId);
        } else {
          setSelectedVerificationId(null);
          setBridge(null);
        }
      } else {
        setVerifications([]);
        setSelectedVerificationId(null);
        setBridge(null);
        setFetchError(
          verifRes.reason instanceof Error
            ? verifRes.reason.message
            : 'Failed to load verification certificates from the control plane.'
        );
      }

      if (ledgerRes.status === 'fulfilled') {
        setLedgerEvents(ledgerRes.value);
      } else {
        setLedgerEvents([]);
        setLedgerError(
          ledgerRes.reason instanceof Error
            ? ledgerRes.reason.message
            : 'Failed to load cryptographic ledger events.'
        );
      }
    } catch (err: unknown) {
      setFetchError(err instanceof Error ? err.message : 'Communication error with verification service.');
      setVerifications([]);
      setSelectedVerificationId(null);
      setBridge(null);
      setLedgerEvents([]);
    } finally {
      setIsLoading(false);
    }
  };

  useEffect(() => {
    fetchVerificationData();
  }, [orgId]);

  const handleSelectVerificationForBridge = async (verificationId: string) => {
    setSelectedVerificationId(verificationId);
    setActiveTab('bridge');
    await loadBridgeForVerification(orgId, verificationId);
  };

  const handleReplayAudit = async () => {
    if (isDemoMode) {
      setDemoBackendNotice(
        'Static Demo Preview: Live SHA-256 ledger replay verification requires the local Veltrix daemon and SQLite/PostgreSQL vault. Displayed blocks are synthetic demonstration fixtures.'
      );
      return;
    }
    setIsAuditing(true);
    setAuditError(null);
    try {
      const res = await api.savings.verifyLedger(orgId);
      setAuditResult(res);
    } catch (err: unknown) {
      setAuditResult(null);
      setAuditError(
        err instanceof Error ? err.message : 'Ledger replay audit request failed.'
      );
    } finally {
      setIsAuditing(false);
    }
  };

  const handleCreateCheckpoint = async () => {
    if (isDemoMode) {
      setDemoBackendNotice(
        'Static Demo Preview: Creating Ed25519 cryptographically signed checkpoints requires the local Veltrix daemon keystore.'
      );
      return;
    }
    setIsCreatingCheckpoint(true);
    setCheckpointError(null);
    try {
      const res = await api.savings.createCheckpoint(orgId);
      setCheckpoint(res);
    } catch (err: unknown) {
      setCheckpoint(null);
      setCheckpointError(
        err instanceof Error ? err.message : 'Failed to create signed ledger checkpoint.'
      );
    } finally {
      setIsCreatingCheckpoint(false);
    }
  };

  const selectedVerification =
    verifications.find((v) => v.id === selectedVerificationId) ?? verifications[0] ?? null;
  const bridgeCurrency = selectedVerification?.currency || 'USD';

  const getStatusBadgeVariant = (status: SavingsVerification['verification_status']) => {
    if (status === 'VERIFIED') return 'verified';
    if (status === 'FAILED' || status === 'NEGATIVE_OUTCOME') return 'danger';
    return 'warning';
  };

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="border-b border-border-subtle pb-4">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
          <div>
            <div className="flex items-center gap-2">
              <span className="text-xs font-mono uppercase font-semibold text-semantic-verified">
                Workflow 4 / 4
              </span>
              <span className="text-text-muted">·</span>
              <span className="text-xs text-text-secondary">Scientific Savings Verification & Cryptographic Ledger</span>
            </div>
            <h1 className="text-xl font-bold text-text-primary tracking-tight mt-0.5 flex items-center gap-2">
              <span>Causal Verification & Cryptographic Ledger</span>
              {isDemoMode && (
                <StatusBadge label="DEMO FIXTURES — NOT VERIFIED CASH" variant="warning" size="sm" />
              )}
            </h1>
          </div>

          <div className="flex items-center bg-surface-elevated p-1 rounded-md border border-border-subtle text-xs">
            <button
              type="button"
              onClick={() => setActiveTab('verification')}
              className={`px-3 py-1.5 rounded font-medium transition-colors focus-ring ${
                activeTab === 'verification'
                  ? 'bg-surface text-text-primary border border-border-strong font-semibold shadow-sm'
                  : 'text-text-secondary hover:text-text-primary'
              }`}
            >
              Verification Certificates
            </button>
            <button
              type="button"
              onClick={() => setActiveTab('bridge')}
              className={`px-3 py-1.5 rounded font-medium transition-colors focus-ring ${
                activeTab === 'bridge'
                  ? 'bg-surface text-text-primary border border-border-strong font-semibold shadow-sm'
                  : 'text-text-secondary hover:text-text-primary'
              }`}
            >
              16-Component Financial Bridge
            </button>
            <button
              type="button"
              onClick={() => setActiveTab('ledger')}
              className={`px-3 py-1.5 rounded font-medium transition-colors focus-ring ${
                activeTab === 'ledger'
                  ? 'bg-surface text-text-primary border border-border-strong font-semibold shadow-sm'
                  : 'text-text-secondary hover:text-text-primary'
              }`}
            >
              Ledger Hash Chain ({ledgerEvents.length})
            </button>
          </div>
        </div>
      </div>

      {demoBackendNotice && (
        <div
          data-testid="verify-demo-backend-notice"
          className="p-3.5 rounded bg-cyan-950/40 border border-cyan-700/60 text-cyan-200 text-xs flex items-center justify-between"
        >
          <div className="flex items-center gap-2">
            <Info className="w-4 h-4 text-cyan-400 shrink-0" />
            <span>{demoBackendNotice}</span>
          </div>
          <button type="button" onClick={() => setDemoBackendNotice(null)} className="underline hover:text-cyan-100">
            Dismiss
          </button>
        </div>
      )}

      {auditError && (
        <div
          data-testid="audit-error-banner"
          className="p-3.5 rounded bg-rose-950/40 border border-rose-800/50 text-rose-300 text-xs flex items-center justify-between"
        >
          <div className="flex items-center gap-2">
            <AlertTriangle className="w-4 h-4 text-rose-400 shrink-0" />
            <span>Replay audit failed: {auditError}</span>
          </div>
          <button type="button" onClick={() => setAuditError(null)} className="underline hover:text-rose-100">
            Dismiss
          </button>
        </div>
      )}

      {auditResult && (
        <div
          data-testid="audit-result-banner"
          className={`p-3.5 rounded text-xs flex items-center justify-between ${
            auditResult.is_continuous && !auditResult.tamper_detected
              ? 'bg-emerald-950/40 border border-emerald-800/50 text-emerald-300'
              : 'bg-rose-950/40 border border-rose-800/50 text-rose-300'
          }`}
        >
          <div className="flex items-center gap-2">
            {auditResult.is_continuous && !auditResult.tamper_detected ? (
              <CheckCircle className="w-4 h-4 text-emerald-400 shrink-0" />
            ) : (
              <AlertTriangle className="w-4 h-4 text-rose-400 shrink-0" />
            )}
            <span>
              {auditResult.is_continuous && !auditResult.tamper_detected
                ? `Replay Audit Completed: Audited ${auditResult.events_audited} sequential ledger blocks (Head #${auditResult.head_sequence}). Mathematical hash chain integrity VALID.`
                : `Ledger Integrity Alert: ${auditResult.error_message || 'Chain discontinuity or tampering detected.'} (${auditResult.events_audited} blocks audited).`}
            </span>
          </div>
          <button type="button" onClick={() => setAuditResult(null)} className="underline hover:opacity-80">
            Dismiss
          </button>
        </div>
      )}

      {/* TAB 1: VERIFICATION CERTIFICATES */}
      {activeTab === 'verification' && (
        <div className="space-y-4">
          <div className="p-3 bg-surface border border-border-subtle rounded-md text-xs text-text-secondary flex items-center gap-2">
            <Info className="w-4 h-4 text-semantic-info shrink-0" />
            <span>
              Veltrix distinguishes strictly between Simulated, Estimated, Verified, and Realized savings.
              Under-sized donor pools (J &lt; 19) or missing in-guest memory telemetry strictly yield
              INSUFFICIENT_EVIDENCE without ungrounded fallbacks.
            </span>
          </div>

          {isLoading ? (
            <div
              data-testid="verifications-loading"
              className="bg-surface border border-border-subtle rounded-md p-8 text-center text-text-secondary text-xs"
            >
              Loading verification certificates from control plane...
            </div>
          ) : fetchError ? (
            <div
              data-testid="verifications-error"
              className="bg-rose-950/30 border border-rose-800/50 rounded-md p-6 text-center text-rose-300 space-y-2"
            >
              <AlertTriangle className="w-6 h-6 mx-auto text-rose-400" />
              <div className="font-semibold text-sm">Unable to Load Verification Certificates</div>
              <p className="text-xs max-w-md mx-auto">{fetchError}</p>
              <button
                type="button"
                onClick={fetchVerificationData}
                className="px-3 py-1.5 rounded bg-surface-elevated border border-border-subtle text-text-primary text-xs font-medium hover:border-border-strong"
              >
                Retry
              </button>
            </div>
          ) : verifications.length === 0 ? (
            <div
              data-testid="verifications-empty-state"
              className="bg-surface border border-border-subtle rounded-md p-8 text-center text-text-muted"
            >
              <FileText className="w-8 h-8 mx-auto mb-2 text-text-disabled" />
              <div className="font-semibold text-text-primary text-sm mb-1">No Verification Records Found</div>
              <p className="text-xs max-w-md mx-auto">
                No causal savings verifications have been recorded for this organization yet.
                Run synthetic benchmark tests or execute an optimization intervention to generate certificates.
              </p>
            </div>
          ) : (
            <div className="grid grid-cols-1 gap-4">
              {verifications.map((cert) => {
                const isVerifiedStatus = cert.verification_status === 'VERIFIED';
                return (
                <div
                  key={cert.id}
                  className="bg-surface border border-border-subtle rounded-md p-5 hover:border-border-strong transition-colors"
                >
                  <div className="flex flex-col sm:flex-row sm:items-start justify-between gap-3 mb-3">
                    <div>
                      <div className="flex flex-wrap items-center gap-2 mb-1">
                        <h2 className="text-sm font-bold text-text-primary">Certificate: {cert.id}</h2>
                        <StatusBadge
                          label={cert.verification_status}
                          variant={getStatusBadgeVariant(cert.verification_status)}
                          size="sm"
                        />
                        <StatusBadge label={`GRADE: ${cert.evidence_grade}`} variant="neutral" size="sm" />
                        <StatusBadge label={cert.savings_classification} variant="info" size="sm" />
                        {cert.is_synthetic ? (
                          <span
                            data-testid="badge-synthetic"
                            className="px-2 py-0.5 rounded text-[10px] font-mono font-semibold bg-purple-950/60 text-purple-300 border border-purple-800/60"
                          >
                            SYNTHETIC BENCHMARK
                          </span>
                        ) : (
                          <span
                            data-testid="badge-production"
                            className="px-2 py-0.5 rounded text-[10px] font-mono font-semibold bg-emerald-950/60 text-emerald-300 border border-emerald-800/60"
                          >
                            PRODUCTION AUDITED
                          </span>
                        )}
                      </div>
                      <span className="text-xs font-mono text-text-muted">
                        Method: {cert.primary_attribution_method}
                        {cert.recommendation_id ? ` · Recommendation: ${cert.recommendation_id}` : ''}
                      </span>
                    </div>

                    <div className="text-left sm:text-right shrink-0">
                      <div
                        className={`text-lg font-bold font-tabular font-mono ${
                          isVerifiedStatus && cert.all_guardrails_passed
                            ? 'text-emerald-400'
                            : cert.verification_status === 'FAILED' || cert.verification_status === 'NEGATIVE_OUTCOME'
                            ? 'text-rose-400'
                            : 'text-amber-400'
                        }`}
                      >
                        {formatMicros(cert.verified_cash_savings_micros, cert.currency)}
                      </div>
                      <div className="text-xs text-text-muted">
                        {isVerifiedStatus && cert.all_guardrails_passed
                          ? 'Verified Net Cash Realization'
                          : 'Unverified / Gated Claim'}
                      </div>
                    </div>
                  </div>

                  <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 my-4 text-xs font-mono">
                    <div className="p-2.5 rounded bg-surface-sunken border border-border-subtle">
                      <span className="text-[10px] uppercase font-sans text-text-muted block">Counterfactual Spend</span>
                      <span className="text-text-primary font-semibold font-tabular">
                        {formatMicros(cert.counterfactual_spend_micros, cert.currency)}
                      </span>
                    </div>
                    <div className="p-2.5 rounded bg-surface-sunken border border-border-subtle">
                      <span className="text-[10px] uppercase font-sans text-text-muted block">Observed Spend</span>
                      <span className="text-text-primary font-semibold font-tabular">
                        {formatMicros(cert.observed_spend_micros, cert.currency)}
                      </span>
                    </div>
                    <div className="p-2.5 rounded bg-surface-sunken border border-border-subtle">
                      <span className="text-[10px] uppercase font-sans text-text-muted block">Gross Efficiency</span>
                      <span className="text-cyan-400 font-semibold font-tabular">
                        {formatMicros(cert.gross_efficiency_savings_micros, cert.currency)}
                      </span>
                    </div>
                    <div className="p-2.5 rounded bg-surface-sunken border border-border-subtle">
                      <span className="text-[10px] uppercase font-sans text-text-muted block">10-Point Guardrails</span>
                      <span className={cert.all_guardrails_passed ? 'text-emerald-400 font-bold font-sans' : 'text-amber-400 font-bold font-sans'}>
                        {cert.all_guardrails_passed ? '10/10 PASSED' : 'GATED'}
                      </span>
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center justify-between gap-2 pt-3 border-t border-border-subtle text-xs text-text-muted">
                    <span className="font-mono text-[10px] truncate max-w-md">
                      Manifest SHA-256: {cert.manifest_sha256}
                    </span>
                    <div className="flex items-center gap-3">
                      <button
                        type="button"
                        onClick={() => handleSelectVerificationForBridge(cert.id)}
                        className="text-semantic-info hover:underline inline-flex items-center gap-1 font-sans font-medium"
                      >
                        <span>Inspect Bridge</span>
                        <ArrowRight className="w-3 h-3" />
                      </button>
                      <span className="font-sans">Certified: {formatIsoDate(cert.created_at)}</span>
                    </div>
                  </div>
                </div>
                );
              })}
            </div>
          )}
        </div>
      )}

      {/* TAB 2: 16-COMPONENT FINANCIAL BRIDGE */}
      {activeTab === 'bridge' && (
        <div className="bg-surface border border-border-subtle rounded-md p-5 space-y-4">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
            <div>
              <h2 className="text-sm font-semibold text-text-primary">16-Component Micro-USD Financial Bridge</h2>
              <p className="text-xs text-text-secondary mt-0.5">
                Exact integer conservation check reconciling gross counterfactual savings down to net realized cash.
              </p>
            </div>
            {verifications.length > 0 && (
              <div className="flex items-center gap-2 text-xs">
                <label htmlFor="bridge-cert-select" className="text-text-secondary font-medium">
                  Certificate:
                </label>
                <select
                  id="bridge-cert-select"
                  value={selectedVerification?.id || ''}
                  onChange={(e) => handleSelectVerificationForBridge(e.target.value)}
                  className="bg-surface-sunken border border-border-subtle rounded px-2.5 py-1 font-mono text-xs text-text-primary focus-ring"
                >
                  {verifications.map((v) => (
                    <option key={v.id} value={v.id}>
                      {v.id} ({v.is_synthetic ? 'SYNTHETIC' : 'PRODUCTION'})
                    </option>
                  ))}
                </select>
              </div>
            )}
          </div>

          {bridgeError ? (
            <div
              data-testid="bridge-error"
              className="p-6 text-center text-rose-300 bg-rose-950/30 border border-rose-800/50 rounded space-y-2"
            >
              <AlertTriangle className="w-6 h-6 mx-auto text-rose-400" />
              <div className="font-semibold text-sm">Failed to Load Financial Bridge</div>
              <p className="text-xs max-w-md mx-auto">{bridgeError}</p>
            </div>
          ) : !bridge ? (
            <div data-testid="bridge-empty-state" className="p-8 text-center text-text-muted border border-border-subtle rounded">
              <FileText className="w-8 h-8 mx-auto mb-2 text-text-disabled" />
              <div className="font-semibold text-text-primary text-sm mb-1">No Financial Bridge Available</div>
              <p className="text-xs max-w-md mx-auto">
                No reconciliation bridge data is available for the current selection. Run a verification evaluation to generate a dynamic 16-component bridge.
              </p>
            </div>
          ) : (
            <div className="space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                <span className="text-text-secondary font-mono">
                  Currency: {bridgeCurrency} · Remainder: {bridge.reconciliation_remainder_micros.toLocaleString()} µUSD
                </span>
                <span data-testid="bridge-conservation-badge">
                  <StatusBadge
                    label={bridge.is_fully_conserved ? 'CONSERVATION VERIFIED (ZERO DRIFT)' : 'RECONCILIATION VARIANCE DETECTED'}
                    variant={bridge.is_fully_conserved ? 'verified' : 'danger'}
                    size="sm"
                  />
                </span>
              </div>
              <div className="overflow-x-auto border border-border-subtle rounded">
                <table className="w-full text-left text-xs font-mono" aria-label="Financial bridge components table">
                  <thead className="bg-surface-sunken border-b border-border-subtle text-text-secondary font-sans font-medium">
                    <tr>
                      <th scope="col" className="px-4 py-2.5">Bridge Component</th>
                      <th scope="col" className="px-4 py-2.5">Accounting Classification</th>
                      <th scope="col" className="px-4 py-2.5 text-right">Value (Micro-{bridgeCurrency})</th>
                      <th scope="col" className="px-4 py-2.5 text-right">Standard {bridgeCurrency}</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border-subtle text-xs">
                    {[
                      { label: 'Gross Counterfactual Baseline Spend', cls: 'Baseline Input', val: bridge.baseline_spend_micros, rowCls: 'font-semibold text-text-primary font-sans', indent: false },
                      { label: 'Workload Volume Variance', cls: 'Activity Normalization', val: bridge.workload_volume_variance_micros, rowCls: 'text-text-secondary', indent: true },
                      { label: 'Workload Mix Variance', cls: 'SKU Shift', val: bridge.workload_mix_variance_micros, rowCls: 'text-text-secondary', indent: true },
                      { label: 'Vendor Rate Variance', cls: 'Catalog Price Change', val: bridge.vendor_rate_variance_micros, rowCls: 'text-text-secondary', indent: true },
                      { label: 'Foreign Exchange Variance', cls: 'Currency Fluctuation', val: bridge.fx_variance_micros, rowCls: 'text-text-secondary', indent: true },
                      { label: 'Volume Discount Tier Preservation', cls: 'Contract Protection', val: bridge.commitment_lock_variance_micros, rowCls: 'text-emerald-400', indent: true },
                      { label: 'Commitment Drawdown Absorption', cls: 'Enterprise Tier', val: bridge.vendor_credits_variance_micros, rowCls: 'text-text-secondary', indent: true },
                      { label: 'Statutory Taxes Variance', cls: 'Tax & Regulatory', val: bridge.statutory_taxes_variance_micros, rowCls: 'text-text-secondary', indent: true },
                      { label: 'Support Charges Variance', cls: 'Enterprise Support', val: bridge.support_charges_variance_micros, rowCls: 'text-text-secondary', indent: true },
                      { label: 'Shared Transit Variance', cls: 'Network Apportionment', val: bridge.shared_transit_variance_micros, rowCls: 'text-text-secondary', indent: true },
                      { label: 'Persistent Storage Variance', cls: 'Retained Volumes', val: bridge.persistent_storage_variance_micros, rowCls: 'text-text-secondary', indent: true },
                      { label: 'Persistent IP Variance', cls: 'Static Addressing', val: bridge.persistent_ip_variance_micros, rowCls: 'text-text-secondary', indent: true },
                      { label: 'Migration Overlap Variance', cls: 'Dual-Run Window', val: bridge.migration_overlap_variance_micros, rowCls: 'text-text-secondary', indent: true },
                      { label: 'Implementation Tooling Cost', cls: 'Operational Friction', val: bridge.implementation_cost_variance_micros > 0 ? -bridge.implementation_cost_variance_micros : bridge.implementation_cost_variance_micros, rowCls: 'text-rose-400', indent: true },
                      { label: 'Restated Billing Variance', cls: 'Invoice Adjustment', val: bridge.restated_billing_variance_micros, rowCls: 'text-text-secondary', indent: true },
                      { label: 'Observed Post-Intervention Actual Spend', cls: 'Observed Billing', val: bridge.final_observed_spend_micros > 0 ? -bridge.final_observed_spend_micros : bridge.final_observed_spend_micros, rowCls: 'text-text-secondary', indent: true },
                    ].map((row) => (
                      <tr key={row.label} className={`hover:bg-surface-elevated ${row.rowCls}`}>
                        <td className={`px-4 py-2 ${row.indent ? 'pl-8' : ''}`}>{row.label}</td>
                        <td className="px-4 py-2 text-text-muted">{row.cls}</td>
                        <td className="px-4 py-2 text-right font-mono font-tabular">
                          {row.val > 0 ? `+${row.val.toLocaleString()}` : row.val.toLocaleString()} µUSD
                        </td>
                        <td className="px-4 py-2 text-right font-mono font-tabular">
                          {formatMicros(row.val, bridgeCurrency)}
                        </td>
                      </tr>
                    ))}
                    <tr className="bg-surface-sunken font-bold text-emerald-400 border-t-2 border-border-strong font-sans">
                      <td className="px-4 py-2.5">
                        Net Realized Cash Savings ({bridge.is_fully_conserved ? 'Conservation Verified' : 'Unconserved'})
                      </td>
                      <td className="px-4 py-2.5 text-text-muted">Authoritative Ledger Credit</td>
                      <td className="px-4 py-2.5 text-right font-mono font-tabular">
                        {bridge.attributed_efficiency_savings_micros > 0
                          ? `+${bridge.attributed_efficiency_savings_micros.toLocaleString()}`
                          : bridge.attributed_efficiency_savings_micros.toLocaleString()} µUSD
                      </td>
                      <td className="px-4 py-2.5 text-right font-mono font-tabular">
                        {formatMicros(bridge.attributed_efficiency_savings_micros, bridgeCurrency)}
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </div>
      )}

      {/* TAB 3: CRYPTOGRAPHIC LEDGER HASH CHAIN */}
      {activeTab === 'ledger' && (
        <div className="bg-surface border border-border-subtle rounded-md p-5 space-y-4">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
            <div>
              <h2 className="text-sm font-semibold text-text-primary">Append-Only Cryptographic Ledger</h2>
              <p className="text-xs text-text-secondary">
                Length-prefixed binary block framing (`VELTRIX-LEDGER-V1`) over a linear SHA-256 hash chain.
              </p>
            </div>

            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={handleReplayAudit}
                disabled={isAuditing}
                className="flex items-center gap-1.5 px-3 py-1.5 rounded bg-surface-elevated hover:bg-surface-sunken border border-border-subtle text-text-primary text-xs font-semibold focus-ring"
              >
                <RefreshCw className={`w-3.5 h-3.5 ${isAuditing ? 'animate-spin' : ''}`} />
                <span>Replay Audit Chain</span>
              </button>
              <button
                type="button"
                onClick={handleCreateCheckpoint}
                disabled={isCreatingCheckpoint}
                className="flex items-center gap-1.5 px-3 py-1.5 rounded bg-emerald-950/40 text-emerald-300 border border-emerald-800/40 hover:bg-emerald-900/40 text-xs font-semibold focus-ring"
              >
                <Key className="w-3.5 h-3.5" />
                <span>{isCreatingCheckpoint ? 'Signing Checkpoint...' : 'Create Signed Checkpoint'}</span>
              </button>
            </div>
          </div>

          {checkpointError && (
            <div
              data-testid="checkpoint-error-banner"
              className="p-3.5 rounded bg-rose-950/40 border border-rose-800/50 text-rose-300 text-xs flex items-center justify-between"
            >
              <span>Checkpoint creation failed: {checkpointError}</span>
              <button type="button" onClick={() => setCheckpointError(null)} className="underline hover:text-rose-100">
                Dismiss
              </button>
            </div>
          )}

          {checkpoint && (
            <div className="p-4 rounded bg-surface-sunken border border-emerald-800/40 text-xs font-mono space-y-1.5">
              <div className="flex items-center justify-between font-sans">
                <span className="font-bold text-emerald-400">
                  Ed25519 Signed Checkpoint #{checkpoint.checkpoint_sequence} Active
                </span>
                <span className="text-text-muted">{checkpoint.event_count} blocks anchored</span>
              </div>
              <div className="text-text-secondary">
                Up to Sequence: #{checkpoint.up_to_ledger_sequence} · Verified Cash: {formatMicros(checkpoint.cumulative_verified_cash_micros, 'USD')}
              </div>
              <div className="text-text-muted truncate">Root Ledger Hash: {checkpoint.root_ledger_hash}</div>
              <div className="text-text-muted truncate">Manifest SHA-256: {checkpoint.checkpoint_manifest_sha256}</div>
              <div className="text-emerald-300 truncate">
                Signature: {checkpoint.detached_signature_b64 || 'Unavailable'}
              </div>
            </div>
          )}

          {ledgerError ? (
            <div
              data-testid="ledger-error"
              className="p-6 text-center text-rose-300 bg-rose-950/30 border border-rose-800/50 rounded space-y-2"
            >
              <AlertTriangle className="w-6 h-6 mx-auto text-rose-400" />
              <div className="font-semibold text-sm">Failed to Load Cryptographic Ledger</div>
              <p className="text-xs max-w-md mx-auto">{ledgerError}</p>
            </div>
          ) : ledgerEvents.length === 0 ? (
            <div
              data-testid="ledger-empty-state"
              className="p-8 text-center text-text-muted border border-border-subtle rounded"
            >
              <Lock className="w-8 h-8 mx-auto mb-2 text-text-disabled" />
              <div className="font-semibold text-text-primary text-sm mb-1">No Ledger Events Recorded</div>
              <p className="text-xs max-w-md mx-auto">
                No savings verification events have been appended to this organization&apos;s ledger yet.
              </p>
            </div>
          ) : (
            <div className="overflow-x-auto border border-border-subtle rounded">
              <table className="w-full text-left text-xs font-mono" aria-label="Ledger event chain table">
                <thead className="bg-surface-sunken text-text-secondary font-sans border-b border-border-subtle font-medium">
                  <tr>
                    <th scope="col" className="px-4 py-2.5">Seq</th>
                    <th scope="col" className="px-4 py-2.5">Event Type</th>
                    <th scope="col" className="px-4 py-2.5">Provenance</th>
                    <th scope="col" className="px-4 py-2.5">Timestamp (UTC)</th>
                    <th scope="col" className="px-4 py-2.5">Canonical Payload Hash</th>
                    <th scope="col" className="px-4 py-2.5">Block Hash</th>
                    <th scope="col" className="px-4 py-2.5 text-center">Status</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border-subtle text-xs">
                  {ledgerEvents.map((evt) => (
                    <tr key={evt.event_id} className="hover:bg-surface-elevated">
                      <td className="px-4 py-2 text-semantic-info font-bold">#{evt.ledger_sequence}</td>
                      <td className="px-4 py-2 font-sans font-medium text-text-primary">{evt.event_type}</td>
                      <td className="px-4 py-2 font-sans">
                        <StatusBadge
                          label={evt.is_synthetic ? 'SYNTHETIC' : 'PRODUCTION'}
                          variant={evt.is_synthetic ? 'info' : 'verified'}
                          size="sm"
                        />
                      </td>
                      <td className="px-4 py-2 text-text-muted">{formatIsoDate(evt.occurred_at_utc)}</td>
                      <td className="px-4 py-2 text-text-secondary truncate max-w-[140px]" title={evt.canonical_payload_hash}>
                        {evt.canonical_payload_hash.slice(0, 16)}...
                      </td>
                      <td className="px-4 py-2 text-emerald-400 truncate max-w-[140px]" title={evt.current_event_hash}>
                        {evt.current_event_hash.slice(0, 16)}...
                      </td>
                      <td className="px-4 py-2 text-center font-sans">
                        <StatusBadge label="LINK RECORDED" variant="neutral" size="sm" />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </div>
  );
};
