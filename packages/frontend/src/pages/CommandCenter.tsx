import React, { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  TrendingUp,
  ShieldCheck,
  AlertTriangle,
  Zap,
  ArrowRight,
  RefreshCw,
  Search,
  Sliders,
  PlayCircle,
  Copy,
  Check,
  Layers,
} from 'lucide-react';
import { StatusBadge } from '../components/StatusBadge';
import { useAuthStore } from '../auth/useAuthStore';
import { api } from '../api/client';
import { formatCurrency, formatIsoDate, formatMicros } from '../utils/formatters';
import { CostAnomaly, DailySpendPoint, KPISummary, LedgerEvent } from '../types';

export const CommandCenter: React.FC = () => {
  const navigate = useNavigate();
  const { activeOrg, isDemoMode } = useAuthStore();
  const orgId = activeOrg?.id || '9d69fedf-aef6-4f16-8367-b2768ce0de39';

  const [kpis, setKpis] = useState<KPISummary | null>(null);
  const [dailySpend, setDailySpend] = useState<DailySpendPoint[]>([]);
  const [anomalies, setAnomalies] = useState<CostAnomaly[]>([]);
  const [ledgerEvents, setLedgerEvents] = useState<LedgerEvent[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [copiedHash, setCopiedHash] = useState<string | null>(null);

  const loadDashboardData = async () => {
    setIsLoading(true);
    setError(null);
    try {
      const [kpiRes, spendRes, anomRes, ledgerRes] = await Promise.allSettled([
        api.analytics.getKPIs(orgId),
        api.analytics.getDailySpend(orgId, '2026-10-01', '2026-10-14'),
        api.analytics.getAnomalies(orgId),
        api.savings.listLedgerEvents(orgId),
      ]);

      if (kpiRes.status === 'fulfilled') {
        const fetchedKpis = kpiRes.value;
        setKpis({
          ...fetchedKpis,
          open_anomalies_count:
            anomRes.status === 'fulfilled'
              ? anomRes.value.length
              : fetchedKpis.open_anomalies_count ?? null,
        });
      } else {
        setKpis(null);
        setError(
          kpiRes.reason instanceof Error
            ? kpiRes.reason.message
            : 'Unable to load financial KPIs from the control plane.'
        );
      }

      if (spendRes.status === 'fulfilled') {
        setDailySpend(spendRes.value);
      } else {
        setDailySpend([]);
      }

      if (anomRes.status === 'fulfilled') {
        setAnomalies(anomRes.value);
      } else {
        setAnomalies([]);
      }

      if (ledgerRes.status === 'fulfilled') {
        setLedgerEvents(ledgerRes.value.slice(-5));
      } else {
        setLedgerEvents([]);
      }
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to fetch dashboard metrics.');
      setKpis(null);
      setDailySpend([]);
      setAnomalies([]);
      setLedgerEvents([]);
    } finally {
      setIsLoading(false);
    }
  };

  useEffect(() => {
    loadDashboardData();
  }, [orgId]);

  const copyHash = (hash: string) => {
    navigator.clipboard.writeText(hash);
    setCopiedHash(hash);
    setTimeout(() => setCopiedHash(null), 2000);
  };

  // Pre-and-post intervention calculations for daily telemetry
  const preIntervention = dailySpend.slice(0, 7);
  const postIntervention = dailySpend.slice(7);
  const preMean: number | null =
    preIntervention.length > 0
      ? preIntervention.reduce((acc, p) => acc + p.invoiced_spend, 0) / preIntervention.length
      : null;
  const postMean: number | null =
    postIntervention.length > 0
      ? postIntervention.reduce((acc, p) => acc + p.invoiced_spend, 0) / postIntervention.length
      : null;
  const dailyReduction = preMean !== null && postMean !== null ? preMean - postMean : null;
  const pctReduction =
    preMean !== null && preMean > 0 && dailyReduction !== null
      ? (dailyReduction / preMean) * 100
      : null;

  return (
    <div className="space-y-6">
      {/* Page Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 border-b border-border-subtle pb-4">
        <div>
          <div className="flex items-center gap-2">
            <span className="text-[10px] font-mono uppercase tracking-wider text-semantic-info font-bold">
              OPERATIONAL SITUATIONAL AWARENESS
            </span>
            <span className="text-text-muted">·</span>
            <span className="text-xs text-text-muted">FOCUS 1.2 Audited Lakehouse</span>
          </div>
          <h1 className="text-xl font-bold text-text-primary tracking-tight mt-0.5 flex items-center gap-2">
            <span>Command Center</span>
            {isDemoMode && (
              <StatusBadge label="DEMO DATA — UNVERIFIED" variant="warning" size="sm" />
            )}
          </h1>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={loadDashboardData}
            disabled={isLoading}
            className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded bg-surface border border-border-subtle hover:border-border-strong text-text-primary focus-ring transition-colors"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${isLoading ? 'animate-spin' : ''}`} />
            <span>Refresh</span>
          </button>
          <button
            type="button"
            onClick={() => navigate('/investigate')}
            className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold rounded bg-semantic-info/15 text-semantic-info border border-semantic-info/30 hover:bg-semantic-info/20 focus-ring transition-colors"
          >
            <Search className="w-3.5 h-3.5" />
            <span>Investigate Spikes</span>
          </button>
        </div>
      </div>

      {error && (
        <div className="p-3.5 rounded bg-rose-950/40 border border-rose-800/50 text-rose-300 text-xs flex items-center justify-between">
          <span>{error}</span>
          <button type="button" onClick={loadDashboardData} className="underline hover:text-rose-100 font-medium">
            Retry
          </button>
        </div>
      )}

      {/* UNIFIED OPERATIONAL TELEMETRY RIBBON (Replaces 4 disconnected cards) */}
      <div className="bg-surface border border-border-subtle rounded-md grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 divide-y sm:divide-y-0 sm:divide-x divide-border-subtle overflow-hidden">
        {/* Metric 1: MTD Spend */}
        <div className="p-4 sm:p-5 flex flex-col justify-between">
          <div className="flex items-center justify-between mb-2">
            <span className="text-[10px] font-mono uppercase tracking-wider text-text-secondary font-semibold">
              MTD Invoiced Spend
            </span>
            <StatusBadge label="Audited Cash" variant="neutral" size="sm" />
          </div>
          <div className="text-2xl font-bold font-tabular text-text-primary">
            {formatMicros(kpis?.mtd_spend_micros, kpis?.currency || 'USD')}
          </div>
          <div className="flex items-center justify-between text-xs mt-2 pt-2 border-t border-border-subtle">
            <span className="text-text-secondary font-medium font-tabular">
              {kpis?.mom_percentage_change !== undefined && kpis?.mom_percentage_change !== null
                ? `${kpis.mom_percentage_change >= 0 ? '+' : ''}${kpis.mom_percentage_change.toFixed(1)}% vs last cycle`
                : 'Prior cycle baseline N/A'}
            </span>
            <span className="text-text-muted text-[11px] font-mono">Basis: Effective</span>
          </div>
        </div>

        {/* Metric 2: Month-End Forecast */}
        <div className="p-4 sm:p-5 flex flex-col justify-between">
          <div className="flex items-center justify-between mb-2">
            <span className="text-[10px] font-mono uppercase tracking-wider text-text-secondary font-semibold">
              Month-End Run-Rate
            </span>
            <StatusBadge label="STL Model" variant="forecast" size="sm" />
          </div>
          <div className="text-2xl font-bold font-tabular text-text-primary">
            {formatMicros(kpis?.forecasted_month_end_micros, kpis?.currency || 'USD')}
          </div>
          <div className="flex items-center justify-between text-xs mt-2 pt-2 border-t border-border-subtle">
            <span className="text-text-secondary font-tabular">Damped-Trend Smoothing</span>
            <span className="text-text-muted text-[11px] font-mono">80% CI Upper</span>
          </div>
        </div>

        {/* Metric 3: Verified Cash Savings */}
        <div className="p-4 sm:p-5 flex flex-col justify-between">
          <div className="flex items-center justify-between mb-2">
            <span className="text-[10px] font-mono uppercase tracking-wider text-text-secondary font-semibold">
              Verified Cash Savings
            </span>
            <StatusBadge
              label={isDemoMode ? 'DEMO (UNVERIFIED)' : 'Production Only'}
              variant={isDemoMode ? 'warning' : 'verified'}
              size="sm"
            />
          </div>
          <div className={`text-2xl font-bold font-tabular ${isDemoMode ? 'text-amber-400' : 'text-emerald-400'}`}>
            {formatMicros(kpis?.verified_cash_savings_micros, kpis?.currency || 'USD')}
          </div>
          <div className="flex items-center justify-between text-xs mt-2 pt-2 border-t border-border-subtle">
            <span className="text-text-secondary font-medium font-tabular">
              {isDemoMode && kpis?.synthetic_verified_cash_savings_micros
                ? `Simulated Demo Opportunity: ${formatMicros(kpis.synthetic_verified_cash_savings_micros, kpis.currency || 'USD')}`
                : kpis
                ? `+${formatMicros(kpis.cost_avoidance_micros, kpis.currency || 'USD')} Avoidance`
                : 'Unavailable'}
            </span>
            <span className="text-text-muted text-[11px] font-mono">
              {isDemoMode
                ? 'Unverified Demo'
                : kpis?.synthetic_verified_cash_savings_micros
                ? `Excl. ${formatMicros(kpis.synthetic_verified_cash_savings_micros, kpis.currency || 'USD')} Synth`
                : 'SCM Attributed'}
            </span>
          </div>
        </div>

        {/* Metric 4: Active Anomalies */}
        <div className="p-4 sm:p-5 flex flex-col justify-between">
          <div className="flex items-center justify-between mb-2">
            <span className="text-[10px] font-mono uppercase tracking-wider text-text-secondary font-semibold">
              Anomaly Triage Queue
            </span>
            <StatusBadge
              label={
                kpis?.open_anomalies_count === null || kpis?.open_anomalies_count === undefined
                  ? 'Unknown'
                  : kpis.open_anomalies_count > 0
                  ? 'Attention'
                  : 'Optimal'
              }
              variant={kpis?.open_anomalies_count ? 'danger' : 'verified'}
              size="sm"
            />
          </div>
          <div className="flex items-baseline gap-2">
            <span className="text-2xl font-bold font-tabular text-text-primary">
              {kpis?.open_anomalies_count ?? '—'}
            </span>
            <span className="text-xs text-text-muted">Unresolved alerts</span>
          </div>
          <div className="flex items-center justify-between text-xs mt-2 pt-2 border-t border-border-subtle">
            <span className="text-amber-400 font-medium font-tabular">
              {kpis?.active_recommendations_count !== null && kpis?.active_recommendations_count !== undefined
                ? `${kpis.active_recommendations_count} Rightsizing Queued`
                : 'Rightsizing via Optimize'}
            </span>
            <span className="text-text-muted text-[11px] font-mono">CUSUM Filter</span>
          </div>
        </div>
      </div>

      {/* CENTRAL OPERATIONAL WORKSPACE (2/3 Timeline + 1/3 Anomaly Triage) */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        {/* Left 2/3: 14-Day Spend Velocity & Intervention Timeline */}
        <div className="lg:col-span-2 bg-surface border border-border-subtle rounded-md p-5 flex flex-col justify-between">
          <div>
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 mb-4 pb-3 border-b border-border-subtle">
              <div>
                <h2 className="text-sm font-semibold text-text-primary">
                  14-Day Spend Velocity & Intervention Timeline
                </h2>
                <p className="text-xs text-text-secondary">
                  Effective daily cost trajectory with Day 7 rightsizing step-change marker
                </p>
              </div>
              <div className="flex items-center gap-2">
                <span className="px-2 py-0.5 rounded text-[10px] font-mono bg-surface-sunken border border-border-subtle text-text-secondary">
                  {pctReduction !== null
                    ? `Intervention: Day 7 (${pctReduction >= 0 ? '-' : '+'}${Math.abs(pctReduction).toFixed(1)}%)`
                    : 'Trajectory Awaiting Telemetry'}
                </span>
              </div>
            </div>

            {/* Accessible Proportional Bar Chart */}
            <div className="h-44 flex items-end gap-2 pt-4 pb-1 border-b border-border-subtle overflow-x-auto">
              {dailySpend.length === 0 ? (
                <div className="w-full h-full flex items-center justify-center text-xs text-text-muted">
                  No daily spend telemetry available for this period.
                </div>
              ) : (
                dailySpend.map((point, idx) => {
                  const maxVal = Math.max(...dailySpend.map((d) => d.invoiced_spend), 1);
                  const heightPercent = Math.max(16, Math.round((point.invoiced_spend / maxVal) * 100));
                  const isPostIntervention = idx >= 7;

                  return (
                    <div
                      key={point.date}
                      className="flex-1 flex flex-col items-center gap-1.5 min-w-[32px] group relative"
                    >
                      {idx === 7 && (
                        <span className="absolute -top-6 text-[9px] font-mono uppercase bg-emerald-950 text-emerald-400 border border-emerald-800/80 px-1 rounded whitespace-nowrap z-10">
                          Rightsize
                        </span>
                      )}

                      <div
                        className={`w-full rounded-t transition-all ${
                          isPostIntervention
                            ? 'bg-emerald-500/30 group-hover:bg-emerald-500/50 border-t-2 border-emerald-400'
                            : 'bg-semantic-info/25 group-hover:bg-semantic-info/40 border-t-2 border-semantic-info/60'
                        }`}
                        style={{ height: `${heightPercent}%` }}
                        title={`${point.date}: ${formatCurrency(point.invoiced_spend)} (${
                          isPostIntervention ? 'Post-intervention' : 'Baseline'
                        })`}
                      />
                      <span className="text-[10px] text-text-muted font-mono truncate w-full text-center">
                        {point.date.slice(8)}
                      </span>
                    </div>
                  );
                })
              )}
            </div>
          </div>

          {/* Compact Telemetry Summary Ribbon */}
          <div className="grid grid-cols-3 gap-2 pt-4 text-xs">
            <div className="p-2.5 rounded bg-surface-sunken border border-border-subtle">
              <div className="text-[10px] font-mono text-text-muted uppercase">Pre-Intervention Mean</div>
              <div className="font-mono font-bold text-text-primary text-sm mt-0.5">
                {preMean !== null ? `${formatCurrency(preMean)}/day` : '—'}
              </div>
            </div>
            <div className="p-2.5 rounded bg-surface-sunken border border-border-subtle">
              <div className="text-[10px] font-mono text-text-muted uppercase">Post-Intervention Velocity</div>
              <div className="font-mono font-bold text-emerald-400 text-sm mt-0.5">
                {postMean !== null ? `${formatCurrency(postMean)}/day` : '—'}
              </div>
            </div>
            <div className="p-2.5 rounded bg-surface-sunken border border-border-subtle">
              <div className="text-[10px] font-mono text-text-muted uppercase">Cash Run-Rate Reduction</div>
              <div className="font-mono font-bold text-emerald-400 text-sm mt-0.5">
                {dailyReduction !== null && pctReduction !== null
                  ? `-${formatCurrency(dailyReduction)}/day (-${pctReduction.toFixed(1)}%)`
                  : '—'}
              </div>
            </div>
          </div>
        </div>

        {/* Right 1/3: Active Anomaly Triage Console */}
        <div className="bg-surface border border-border-subtle rounded-md p-5 flex flex-col justify-between">
          <div>
            <div className="flex items-center justify-between pb-3 border-b border-border-subtle mb-3">
              <div className="flex items-center gap-2">
                <AlertTriangle className="w-4 h-4 text-rose-400" />
                <h2 className="text-sm font-semibold text-text-primary">Anomaly Triage Queue</h2>
              </div>
              <StatusBadge
                label={`${anomalies.length} ALERTS`}
                variant={anomalies.length > 0 ? 'danger' : 'verified'}
                size="sm"
              />
            </div>

            <div className="space-y-3">
              {anomalies.length === 0 ? (
                <div className="p-4 text-center text-xs text-text-muted border border-border-subtle rounded bg-surface-sunken">
                  No active spend anomalies detected.
                </div>
              ) : (
                anomalies.map((anom) => (
                <div
                  key={anom.anomaly_id}
                  className="p-3 rounded bg-surface-sunken border border-border-subtle flex flex-col gap-2 text-xs"
                >
                  <div className="flex items-center justify-between">
                    <span className="font-semibold text-text-primary truncate max-w-[160px]">
                      {anom.service_name}
                    </span>
                    <StatusBadge
                      label={`+${anom.z_score.toFixed(2)}σ`}
                      variant={anom.severity === 'CRITICAL' ? 'danger' : 'warning'}
                      size="sm"
                    />
                  </div>

                  <p className="text-[11px] text-text-secondary leading-snug line-clamp-2">
                    {anom.explanation}
                  </p>

                  <div className="flex items-center justify-between pt-1 border-t border-border-subtle/60 text-[11px]">
                    <span className="font-mono font-semibold text-rose-400">
                      +{formatMicros(anom.materiality_micros, 'USD')}/day
                    </span>
                    <button
                      type="button"
                      onClick={() =>
                        navigate(
                          `/investigate?anomaly=${anom.anomaly_id}&service=${encodeURIComponent(
                            anom.service_name
                          )}`
                        )
                      }
                      className="text-semantic-info hover:underline inline-flex items-center gap-1 font-medium"
                    >
                      <span>Investigate</span>
                      <ArrowRight className="w-3 h-3" />
                    </button>
                  </div>
                </div>
                ))
              )}
            </div>
          </div>

          <div className="pt-3 mt-3 border-t border-border-subtle">
            <button
              type="button"
              onClick={() => navigate('/investigate')}
              className="w-full py-1.5 px-3 text-xs font-medium rounded bg-surface-elevated hover:bg-surface-sunken border border-border-subtle text-text-primary flex items-center justify-center gap-1.5 focus-ring transition-colors"
            >
              <span>Open Cost Explorer & Dimensional OLAP</span>
              <ArrowRight className="w-3.5 h-3.5" />
            </button>
          </div>
        </div>
      </div>

      {/* BOTTOM AUDIT WORKSPACE: Cryptographic Savings Ledger Log */}
      <div className="bg-surface border border-border-subtle rounded-md p-5">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-3 border-b border-border-subtle mb-4">
          <div className="flex items-center gap-2">
            <ShieldCheck className="w-4 h-4 text-emerald-400" />
            <div>
              <h2 className="text-sm font-semibold text-text-primary">
                Cryptographic Savings Ledger Stream
              </h2>
              <p className="text-xs text-text-secondary">
                Immutable SHA-256 hash-chain guaranteeing mathematical non-repudiation of verified savings
              </p>
            </div>
          </div>
          <div className="flex items-center gap-2">
            <StatusBadge label="SHA-256 Tamper-Evident" variant="verified" size="sm" />
            <button
              type="button"
              onClick={() => navigate('/verify')}
              className="text-xs text-semantic-info hover:underline inline-flex items-center gap-1 font-medium ml-2"
            >
              <span>Replay Ledger Audit</span>
              <ArrowRight className="w-3.5 h-3.5" />
            </button>
          </div>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs border-collapse">
            <thead>
              <tr className="border-b border-border-subtle text-[11px] font-mono uppercase text-text-secondary">
                <th className="py-2 px-3">Sequence</th>
                <th className="py-2 px-3">Timestamp (UTC)</th>
                <th className="py-2 px-3">Event Type</th>
                <th className="py-2 px-3">Payload SHA-256</th>
                <th className="py-2 px-3 text-right">Integrity Verification</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-subtle font-mono text-[11px]">
              {ledgerEvents.length === 0 ? (
                <tr>
                  <td colSpan={5} className="py-6 px-3 text-center font-sans text-xs text-text-muted">
                    No cryptographic ledger events recorded for this organization yet.
                  </td>
                </tr>
              ) : (
                ledgerEvents.map((evt) => (
                  <tr key={evt.event_id} className="hover:bg-surface-elevated/40 transition-colors">
                    <td className="py-2.5 px-3 font-bold text-semantic-info">
                      #{String(evt.ledger_sequence).padStart(4, '0')}
                    </td>
                    <td className="py-2.5 px-3 text-text-secondary font-sans">
                      {formatIsoDate(evt.occurred_at_utc)}
                    </td>
                    <td className="py-2.5 px-3">
                      <span className="px-2 py-0.5 rounded bg-surface-sunken border border-border-subtle text-text-primary font-sans text-xs">
                        {evt.event_type}
                      </span>
                    </td>
                    <td className="py-2.5 px-3">
                      <div className="flex items-center gap-1.5 text-text-muted">
                        <span>{evt.current_event_hash.slice(0, 16)}...</span>
                        <button
                          type="button"
                          onClick={() => copyHash(evt.current_event_hash)}
                          className="p-1 hover:text-text-primary rounded focus-ring"
                          title="Copy full SHA-256"
                        >
                          {copiedHash === evt.current_event_hash ? (
                            <Check className="w-3 h-3 text-emerald-400" />
                          ) : (
                            <Copy className="w-3 h-3" />
                          )}
                        </button>
                      </div>
                    </td>
                    <td className="py-2.5 px-3 text-right">
                      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-emerald-950/60 border border-emerald-800/80 text-emerald-400 text-[10px]">
                        <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse" />
                        {evt.is_synthetic ? 'SYNTHETIC' : 'RECORDED'}
                      </span>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* CORE WORKFLOW STEPPING BAR */}
      <div className="p-4 rounded-md bg-surface-elevated border border-border-subtle flex flex-col sm:flex-row items-center justify-between gap-3 text-xs">
        <div className="flex items-center gap-2 text-text-secondary">
          <Zap className="w-4 h-4 text-semantic-info" />
          <span className="font-semibold text-text-primary">Continuous FinOps Cycle:</span>
          <span>Investigate → Optimize → Simulate → Verify</span>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => navigate('/optimize')}
            className="px-3 py-1.5 rounded bg-surface border border-border-subtle hover:border-border-strong text-text-primary font-medium focus-ring transition-colors flex items-center gap-1.5"
          >
            <Sliders className="w-3.5 h-3.5 text-text-secondary" />
            <span>Rightsizing Dossiers</span>
          </button>
          <button
            type="button"
            onClick={() => navigate('/simulate')}
            className="px-3 py-1.5 rounded bg-surface border border-border-subtle hover:border-border-strong text-text-primary font-medium focus-ring transition-colors flex items-center gap-1.5"
          >
            <PlayCircle className="w-3.5 h-3.5 text-semantic-info" />
            <span>Counterfactual Sandbox</span>
          </button>
        </div>
      </div>
    </div>
  );
};
