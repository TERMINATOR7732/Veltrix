import React, { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Search,
  Sliders,
  Calendar,
  Table as TableIcon,
  BarChart3,
  Download,
  Info,
  CheckCircle,
  AlertTriangle,
  ArrowRight,
  TrendingDown,
  TrendingUp,
} from 'lucide-react';
import { StatusBadge } from '../components/StatusBadge';
import { useAuthStore } from '../auth/useAuthStore';
import { api } from '../api/client';
import { formatCurrency, formatMicros, formatIsoDate } from '../utils/formatters';
import { CostAnomaly, ServiceSpendBreakdown, SpendForecast } from '../types';

export const Investigate: React.FC = () => {
  const navigate = useNavigate();
  const { activeOrg, isDemoMode } = useAuthStore();
  const orgId = activeOrg?.id || '9d69fedf-aef6-4f16-8367-b2768ce0de39';

  const [activeTab, setActiveTab] = useState<'explorer' | 'anomalies' | 'forecasts'>('explorer');
  const [costBasis, setCostBasis] = useState('Effective Cost');
  const [dimension, setDimension] = useState('Service Name');
  const [timeRange, setTimeRange] = useState('30d');
  const [searchFilter, setSearchFilter] = useState('');
  const [actionBanner, setActionBanner] = useState<string | null>(null);

  const [serviceSpend, setServiceSpend] = useState<ServiceSpendBreakdown[]>([]);
  const [anomalies, setAnomalies] = useState<CostAnomaly[]>([]);
  const [forecast, setForecast] = useState<SpendForecast | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [fetchError, setFetchError] = useState<string | null>(null);

  const handleDismissAnomaly = (anomalyId: string) => {
    setAnomalies((prev) =>
      prev.map((a) => (a.anomaly_id === anomalyId ? { ...a, status: 'DISMISSED' } : a))
    );
    setActionBanner(`Anomaly ${anomalyId} marked as dismissed.`);
    setTimeout(() => setActionBanner(null), 4000);
  };

  const handleConvertToRightsizing = (anom: CostAnomaly) => {
    navigate(`/optimize?anomaly=${anom.anomaly_id}&service=${encodeURIComponent(anom.service_name)}`);
  };

  const handleExportCSV = () => {
    const headers = ['Dimension Entity', 'Invoiced Spend (USD)', 'Micro-USD Minor Units', 'Estate Share (%)'];
    const rows = filteredServices.map((s) => [
      `"${s.service_name.replace(/"/g, '""')}"`,
      (s.invoiced_spend ?? (s.invoiced_spend_micros ? s.invoiced_spend_micros / 1000000 : 0)).toFixed(2),
      s.invoiced_spend_micros ?? 0,
      (s.share_percent ?? 0).toFixed(1),
    ]);
    const csvContent = [headers.join(','), ...rows.map((r) => r.join(','))].join('\n');
    const blob = new Blob([csvContent], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.setAttribute('href', url);
    link.setAttribute('download', `veltrix_spend_olap_${new Date().toISOString().slice(0, 10)}.csv`);
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
  };

  useEffect(() => {
    const fetchData = async () => {
      setIsLoading(true);
      setFetchError(null);
      try {
        const [servicesRes, anomaliesRes, forecastRes] = await Promise.allSettled([
          api.analytics.getServiceSpend(orgId),
          api.analytics.getAnomalies(orgId),
          api.analytics.getForecast(orgId, 30),
        ]);

        // Fail-closed: use API data or empty arrays — never populate with illustrative data.
        if (servicesRes.status === 'fulfilled') {
          setServiceSpend(servicesRes.value);
        } else {
          setServiceSpend([]);
        }

        if (anomaliesRes.status === 'fulfilled') {
          setAnomalies(anomaliesRes.value);
        } else {
          setAnomalies([]);
        }

        if (forecastRes.status === 'fulfilled') {
          setForecast(forecastRes.value);
        } else {
          setForecast(null);
        }

        // Surface fetch error only if ALL three calls failed.
        if (
          servicesRes.status === 'rejected' &&
          anomaliesRes.status === 'rejected' &&
          forecastRes.status === 'rejected'
        ) {
          const reason = (servicesRes as PromiseRejectedResult).reason;
          setFetchError(
            reason instanceof Error ? reason.message : 'Failed to load analytics data. Check API connectivity.'
          );
        }
      } catch (err: unknown) {
        setServiceSpend([]);
        setAnomalies([]);
        setForecast(null);
        setFetchError(err instanceof Error ? err.message : 'Unexpected error loading analytics data.');
      } finally {
        setIsLoading(false);
      }
    };

    fetchData();
  }, [orgId]);

  const filteredServices = serviceSpend.filter((s) =>
    s.service_name.toLowerCase().includes(searchFilter.toLowerCase())
  );

  const totalSpend = filteredServices.reduce(
    (acc, s) => acc + (s.invoiced_spend ?? (s.invoiced_spend_micros ? s.invoiced_spend_micros / 1000000 : 0)),
    0
  );

  return (
    <div className="space-y-6">
      {/* API error banner — shown when all analytics calls fail (fail-closed: no synthetic fallback data shown) */}
      {fetchError && (
        <div
          className="p-3.5 rounded bg-red-950/40 border border-red-800/50 text-red-300 text-xs flex items-center justify-between"
          data-testid="investigate-error"
        >
          <div className="flex items-center gap-2">
            <AlertTriangle className="w-4 h-4 text-red-400 shrink-0" />
            <span><span className="font-semibold">Analytics unavailable:</span> {fetchError}</span>
          </div>
          <button type="button" onClick={() => setFetchError(null)} className="underline hover:text-red-100">
            Dismiss
          </button>
        </div>
      )}

      {/* Loading state */}
      {isLoading && (
        <div
          className="flex items-center justify-center py-12 text-text-secondary text-sm"
          data-testid="investigate-loading"
        >
          <span className="animate-spin mr-2">⟳</span>
          <span>Loading analytics data…</span>
        </div>
      )}

      {/* Empty state — data loaded but no records for this org */}
      {!isLoading && !fetchError && serviceSpend.length === 0 && activeTab === 'explorer' && (
        <div
          className="p-6 rounded bg-surface border border-border-subtle text-center text-text-secondary text-sm"
          data-testid="investigate-empty"
        >
          No spend data available for this organization. Upload a FOCUS 1.2 billing file to get started.
        </div>
      )}

      {/* Header and Workflow Identity */}
      <div className="border-b border-border-subtle pb-4">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
          <div>
            <div className="flex items-center gap-2">
              <span className="text-[10px] font-mono uppercase font-bold text-semantic-info">
                WORKFLOW 1 / 4
              </span>
              <span className="text-text-muted">·</span>
              <span className="text-xs text-text-secondary">Root-Cause FinOps Analytics</span>
            </div>
            <h1 className="text-xl font-bold text-text-primary tracking-tight mt-0.5 flex items-center gap-2">
              <span>Cost & Anomaly Investigation</span>
              {isDemoMode && (
                <StatusBadge label="DEMO DATA" variant="warning" size="sm" />
              )}
            </h1>
          </div>

          {/* Workflow Tabs */}
          <div className="flex items-center bg-surface-elevated p-1 rounded-md border border-border-subtle text-xs">
            <button
              type="button"
              onClick={() => setActiveTab('explorer')}
              className={`px-3 py-1.5 rounded font-medium transition-colors focus-ring ${
                activeTab === 'explorer'
                  ? 'bg-surface text-text-primary border border-border-strong font-semibold shadow-sm'
                  : 'text-text-secondary hover:text-text-primary'
              }`}
            >
              Cost Explorer
            </button>
            <button
              type="button"
              onClick={() => setActiveTab('anomalies')}
              className={`px-3 py-1.5 rounded font-medium transition-colors focus-ring ${
                activeTab === 'anomalies'
                  ? 'bg-surface text-text-primary border border-border-strong font-semibold shadow-sm'
                  : 'text-text-secondary hover:text-text-primary'
              }`}
            >
              Anomalies ({anomalies.length})
            </button>
            <button
              type="button"
              onClick={() => setActiveTab('forecasts')}
              className={`px-3 py-1.5 rounded font-medium transition-colors focus-ring ${
                activeTab === 'forecasts'
                  ? 'bg-surface text-text-primary border border-border-strong font-semibold shadow-sm'
                  : 'text-text-secondary hover:text-text-primary'
              }`}
            >
              Statistical Forecast
            </button>
          </div>
        </div>
      </div>

      {/* TAB 1: COST EXPLORER (High-Density Multi-Dimensional OLAP Workbench) */}
      {activeTab === 'explorer' && (
        <div className="space-y-4">
          {/* Controls Bar */}
          <div className="p-3 bg-surface border border-border-subtle rounded-md flex flex-wrap items-center justify-between gap-3 text-xs">
            <div className="flex flex-wrap items-center gap-3">
              {/* Cost Basis Selector */}
              <div className="flex items-center gap-1.5">
                <span className="text-text-muted font-medium">Cost Basis:</span>
                <select
                  value={costBasis}
                  onChange={(e) => setCostBasis(e.target.value)}
                  className="bg-surface-sunken border border-border-subtle text-text-primary px-2.5 py-1 rounded focus-ring font-sans"
                >
                  <option value="Effective Cost">Effective Cost (Default)</option>
                  <option value="Billed Cost">Billed Cost (Invoice Cash)</option>
                  <option value="Unblended Cost">Unblended Cost (List Rate)</option>
                </select>
              </div>

              {/* Dimension Grouping */}
              <div className="flex items-center gap-1.5">
                <span className="text-text-muted font-medium">Group By:</span>
                <select
                  value={dimension}
                  onChange={(e) => setDimension(e.target.value)}
                  className="bg-surface-sunken border border-border-subtle text-text-primary px-2.5 py-1 rounded focus-ring font-sans"
                >
                  <option value="Service Name">Service Name</option>
                  <option value="Region">Region</option>
                  <option value="Account ID">IBM Cloud Account ID</option>
                </select>
              </div>

              {/* Time Range */}
              <div className="flex items-center gap-1.5">
                <span className="text-text-muted font-medium">Window:</span>
                <select
                  value={timeRange}
                  onChange={(e) => setTimeRange(e.target.value)}
                  className="bg-surface-sunken border border-border-subtle text-text-primary px-2.5 py-1 rounded focus-ring font-sans"
                >
                  <option value="7d">Last 7 Days</option>
                  <option value="14d">Last 14 Days</option>
                  <option value="30d">Last 30 Days</option>
                </select>
              </div>
            </div>

            <div className="flex items-center gap-2">
              <div className="relative">
                <Search className="w-3.5 h-3.5 text-text-muted absolute left-2.5 top-2" />
                <input
                  type="text"
                  placeholder="Filter by dimension..."
                  value={searchFilter}
                  onChange={(e) => setSearchFilter(e.target.value)}
                  className="pl-8 pr-3 py-1 bg-surface-sunken border border-border-subtle rounded text-text-primary placeholder:text-text-muted focus-ring text-xs w-48 font-sans"
                />
              </div>

              {/* Export CSV */}
              <button
                type="button"
                onClick={handleExportCSV}
                className="flex items-center gap-1.5 px-2.5 py-1 rounded bg-surface-elevated hover:bg-surface-sunken border border-border-subtle text-text-primary focus-ring transition-colors font-medium"
                title="Export Dimensional OLAP to CSV"
                aria-label="Export Dimensional OLAP to CSV"
              >
                <Download className="w-3.5 h-3.5" />
                <span>Export CSV</span>
              </button>
            </div>
          </div>

          {/* Integrated High-Density OLAP Data Grid with Inline Distribution Bars */}
          <div className="bg-surface border border-border-subtle rounded-md overflow-hidden">
            <div className="px-4 py-3 border-b border-border-subtle flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-xs">
              <div className="flex items-center gap-2">
                <span className="font-semibold text-text-primary">
                  Dimensional Expenditure Grid & Resource Distribution
                </span>
                <span className="text-[10px] font-mono text-text-muted px-1.5 py-0.5 rounded bg-surface-sunken border border-border-subtle">
                  DuckDB Parquet Engine
                </span>
              </div>
              <div className="flex items-center gap-3 text-text-secondary font-mono">
                <span>Total Scope: <strong className="text-text-primary font-tabular">{formatCurrency(totalSpend)}</strong></span>
                <span>·</span>
                <span>{filteredServices.length} Entities</span>
              </div>
            </div>

            <div className="overflow-x-auto">
              <table
                className="w-full text-left text-xs"
                aria-label="Multi-dimensional cost breakdown table"
              >
                <thead className="bg-surface-sunken border-b border-border-subtle text-text-secondary text-[11px] font-mono uppercase">
                  <tr>
                    <th scope="col" className="px-4 py-2.5 font-sans font-medium">Dimension Entity</th>
                    <th scope="col" className="px-4 py-2.5 w-64">Estate Share</th>
                    <th scope="col" className="px-4 py-2.5 text-right">Invoiced Spend (USD)</th>
                    <th scope="col" className="px-4 py-2.5 text-right">Micro-USD Minor Units</th>
                    <th scope="col" className="px-4 py-2.5 text-center">Intervention</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border-subtle font-mono text-xs">
                  {filteredServices.map((row) => {
                    const spendUsd = row.invoiced_spend ?? (row.invoiced_spend_micros ? row.invoiced_spend_micros / 1000000 : 0);
                    const share = row.share_percent ?? 0;

                    return (
                      <tr key={row.service_name} className="hover:bg-surface-elevated/50 transition-colors">
                        <td className="px-4 py-3 font-sans font-medium text-text-primary">
                          <div className="flex items-center gap-2">
                            <span>{row.service_name}</span>
                            {share > 30 && (
                              <span className="text-[10px] px-1.5 py-0.2 rounded bg-amber-950/60 text-amber-400 border border-amber-800/80 font-mono">
                                PRIMARY DRIVER
                              </span>
                            )}
                          </div>
                        </td>
                        <td className="px-4 py-3">
                          <div className="space-y-1">
                            <div className="flex items-center justify-between text-[11px] text-text-secondary">
                              <span className="font-tabular font-medium">{share.toFixed(1)}%</span>
                              <span className="text-[10px] text-text-muted">{formatCurrency(spendUsd)}</span>
                            </div>
                            <div className="w-full bg-surface-sunken h-2 rounded overflow-hidden border border-border-subtle">
                              <div
                                className="bg-semantic-info h-full rounded transition-all duration-300"
                                style={{ width: `${Math.min(100, share)}%` }}
                              />
                            </div>
                          </div>
                        </td>
                        <td className="px-4 py-3 text-right text-text-primary font-tabular font-semibold">
                          {formatCurrency(spendUsd)}
                        </td>
                        <td className="px-4 py-3 text-right text-text-muted font-tabular text-[11px]">
                          {(row.invoiced_spend_micros ?? 0).toLocaleString()} µUSD
                        </td>
                        <td className="px-4 py-3 text-center font-sans">
                          <button
                            type="button"
                            onClick={() => navigate(`/optimize?service=${encodeURIComponent(row.service_name)}`)}
                            className="px-2.5 py-1 rounded text-[11px] font-medium bg-surface-elevated hover:bg-surface-sunken border border-border-subtle text-semantic-info focus-ring transition-colors inline-flex items-center gap-1"
                          >
                            <span>Inspect</span>
                            <ArrowRight className="w-3 h-3" />
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      {/* TAB 2: ANOMALY INVESTIGATION */}
      {activeTab === 'anomalies' && (
        <div className="space-y-4">
          {actionBanner && (
            <div className="p-3.5 rounded bg-emerald-950/40 border border-emerald-800/50 text-emerald-300 text-xs flex items-center justify-between">
              <div className="flex items-center gap-2">
                <CheckCircle className="w-4 h-4 text-emerald-400 shrink-0" />
                <span>{actionBanner}</span>
              </div>
              <button type="button" onClick={() => setActionBanner(null)} className="underline hover:text-emerald-100 font-medium">
                Dismiss
              </button>
            </div>
          )}

          <div className="p-3 bg-surface border border-border-subtle rounded-md text-xs text-text-secondary flex items-center gap-2">
            <Info className="w-4 h-4 text-semantic-info shrink-0" />
            <span>
              Anomalies are detected via non-parametric CUSUM and Extreme Value Theory over 90-day seasonal baselines.
              Severity reflects statistical deviation ($Z$-score); Materiality reflects daily monetary loss.
            </span>
          </div>

          <div className="grid grid-cols-1 gap-4">
            {anomalies.map((anom) => (
              <div
                key={anom.anomaly_id}
                className="bg-surface border border-border-subtle rounded-md p-5 hover:border-border-strong transition-colors"
              >
                <div className="flex flex-col sm:flex-row sm:items-start justify-between gap-3 mb-3">
                  <div>
                    <div className="flex items-center gap-2.5 mb-1">
                      <h2 className="text-sm font-bold text-text-primary">{anom.service_name}</h2>
                      <StatusBadge
                        label={`SEVERITY: ${anom.severity}`}
                        variant={anom.severity === 'CRITICAL' ? 'danger' : 'warning'}
                        size="sm"
                      />
                      <StatusBadge
                        label={`Z-SCORE: +${(anom.z_score ?? 0).toFixed(2)}`}
                        variant="neutral"
                        size="sm"
                      />
                      <StatusBadge label={anom.status} variant="info" size="sm" />
                    </div>
                    <span className="text-xs text-text-muted font-mono">
                      Detected: {formatIsoDate(anom.detected_date)} · ID: {anom.anomaly_id}
                    </span>
                  </div>

                  <div className="text-left sm:text-right shrink-0">
                    <div className="text-base font-bold text-rose-400 font-tabular font-mono">
                      +{formatMicros(anom.materiality_micros, 'USD')}/day
                    </div>
                    <div className="text-xs text-text-muted font-mono">
                      Expected Baseline: {formatMicros(anom.expected_spend_micros, 'USD')}
                    </div>
                  </div>
                </div>

                <div className="p-3 rounded bg-surface-sunken border border-border-subtle text-xs text-text-secondary mb-4 leading-relaxed">
                  <span className="font-semibold text-text-primary">Root-Cause Hypothesis: </span>
                  {anom.explanation}
                </div>

                <div className="flex flex-wrap items-center justify-between gap-3 pt-3 border-t border-border-subtle text-xs">
                  <div className="flex items-center gap-2">
                    <span className="text-text-muted">Actual Run-Rate:</span>
                    <span className="font-mono font-semibold text-text-primary">
                      {formatMicros(anom.actual_spend_micros, 'USD')}
                    </span>
                  </div>

                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => handleDismissAnomaly(anom.anomaly_id)}
                      className="px-3 py-1 rounded bg-surface-elevated hover:bg-surface-sunken border border-border-subtle text-text-primary font-medium focus-ring"
                    >
                      Dismiss False Positive
                    </button>
                    <button
                      type="button"
                      onClick={() => handleConvertToRightsizing(anom)}
                      className="px-3 py-1 rounded bg-semantic-info/15 text-semantic-info border border-semantic-info/30 hover:bg-semantic-info/20 font-medium focus-ring inline-flex items-center gap-1.5"
                    >
                      <Sliders className="w-3.5 h-3.5" />
                      <span>Convert to Rightsizing Action</span>
                    </button>
                  </div>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* TAB 3: SPEND FORECAST */}
      {activeTab === 'forecasts' && (
        <div className="space-y-4">
          <div className="bg-surface border border-border-subtle rounded-md p-5">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 mb-4 pb-3 border-b border-border-subtle">
              <div>
                <h2 className="text-sm font-semibold text-text-primary">Statistical Expenditure Forecast</h2>
                <p className="text-xs text-text-secondary">
                  Model: {forecast?.model_name || 'Gardner-McKenzie Damped-Trend Smoothing'}
                </p>
              </div>
              <StatusBadge label="80% & 95% Confidence Bounds" variant="forecast" size="sm" />
            </div>

            {/* Forecast Data Table */}
            <div className="overflow-x-auto border border-border-subtle rounded">
              <table
                className="w-full text-left text-xs font-mono"
                aria-label="Spend forecast projection table"
              >
                <thead className="bg-surface-sunken text-text-secondary border-b border-border-subtle text-[11px] uppercase">
                  <tr>
                    <th scope="col" className="px-4 py-2.5 font-sans font-medium">Projection Date</th>
                    <th scope="col" className="px-4 py-2.5 text-right">Point Forecast (USD)</th>
                    <th scope="col" className="px-4 py-2.5 text-right">80% Uncertainty Band</th>
                    <th scope="col" className="px-4 py-2.5 text-right">95% Uncertainty Band</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border-subtle">
                  {forecast?.forecast_dates.map((date, idx) => (
                    <tr key={date} className="hover:bg-surface-elevated">
                      <td className="px-4 py-2.5 text-text-primary font-sans">{date}</td>
                      <td className="px-4 py-2.5 text-right text-purple-300 font-semibold font-tabular">
                        {formatMicros(forecast.point_forecast_micros[idx], 'USD')}
                      </td>
                      <td className="px-4 py-2.5 text-right text-text-secondary font-tabular">
                        {formatMicros(forecast.lower_80_micros[idx], 'USD')} –{' '}
                        {formatMicros(forecast.upper_80_micros[idx], 'USD')}
                      </td>
                      <td className="px-4 py-2.5 text-right text-text-muted font-tabular">
                        {formatMicros(forecast.lower_95_micros[idx], 'USD')} –{' '}
                        {formatMicros(forecast.upper_95_micros[idx], 'USD')}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
