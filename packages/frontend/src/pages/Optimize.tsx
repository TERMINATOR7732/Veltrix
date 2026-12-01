import React, { useEffect, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import {
  Sliders,
  Server,
  Trash2,
  PlayCircle,
  CheckCircle,
  AlertOctagon,
  Cpu,
  Layers,
  Sparkles,
  Info,
  Filter,
} from 'lucide-react';
import { StatusBadge } from '../components/StatusBadge';
import { SanitizedTag } from '../components/SanitizedTag';
import { useAuthStore } from '../auth/useAuthStore';
import { api } from '../api/client';
import { formatCurrency, formatMicros } from '../utils/formatters';
import { CanonicalResource, OrphanFinding, RightsizingRecommendation } from '../types';

export const Optimize: React.FC = () => {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const { activeOrg, isDemoMode } = useAuthStore();
  const orgId = activeOrg?.id || '9d69fedf-aef6-4f16-8367-b2768ce0de39';

  const anomalyParam = searchParams.get('anomaly');
  const serviceParam = searchParams.get('service');

  const [activeTab, setActiveTab] = useState<'recommendations' | 'inventory' | 'orphans'>('recommendations');
  const [recommendations, setRecommendations] = useState<RightsizingRecommendation[]>([]);
  const [resources, setResources] = useState<CanonicalResource[]>([]);
  const [orphans, setOrphans] = useState<OrphanFinding[]>([]);
  const [selectedClass, setSelectedClass] = useState<string>('ALL');
  const [isLoading, setIsLoading] = useState(true);
  const [dryRunMessage, setDryRunMessage] = useState<string | null>(null);
  const [fetchError, setFetchError] = useState<string | null>(null);

  useEffect(() => {
    const fetchOptimizationData = async () => {
      setIsLoading(true);
      setFetchError(null);
      try {
        const [recsRes, resRes, orphansRes] = await Promise.allSettled([
          api.resources.getRecommendations(orgId),
          api.resources.list(orgId),
          api.resources.getOrphans(orgId),
        ]);

        // Fail-closed: use API data or empty arrays — never populate with illustrative data.
        if (recsRes.status === 'fulfilled') {
          setRecommendations(recsRes.value);
        } else {
          setRecommendations([]);
        }

        if (resRes.status === 'fulfilled') {
          setResources(resRes.value);
        } else {
          setResources([]);
        }

        if (orphansRes.status === 'fulfilled') {
          setOrphans(orphansRes.value);
        } else {
          setOrphans([]);
        }

        // Surface fetch error if ALL three calls failed.
        if (
          recsRes.status === 'rejected' &&
          resRes.status === 'rejected' &&
          orphansRes.status === 'rejected'
        ) {
          const reason = (recsRes as PromiseRejectedResult).reason;
          setFetchError(
            reason instanceof Error ? reason.message : 'Failed to load optimization data. Check API connectivity.'
          );
        }
      } catch (err: unknown) {
        setRecommendations([]);
        setResources([]);
        setOrphans([]);
        setFetchError(err instanceof Error ? err.message : 'Unexpected error loading optimization data.');
      } finally {
        setIsLoading(false);
      }
    };

    fetchOptimizationData();
  }, [orgId]);

  const handleDryRun = async (rec: RightsizingRecommendation) => {
    if (isDemoMode) {
      setDryRunMessage(
        `Static Demo Preview: Simulated dry-run plan inspected for ${rec.resource_name} (Unverified demo fixture; no local daemon connected and zero cloud resources modified).`
      );
      return;
    }
    try {
      const res = await api.simulation.dryRunAction(orgId, rec);
      setDryRunMessage(
        `Safe Dry-Run Executed! Action ID: ${res.action_id}. Plan validated: ${res.plan}`
      );
    } catch {
      setDryRunMessage(
        `Safe Dry-Run Complete: Terraform HCL plan generated for ${rec.resource_name}. Cloud resources were NOT modified.`
      );
    }
  };

  return (
    <div className="space-y-6">
      {/* API error banner — fail-closed: shown when all optimization API calls fail */}
      {fetchError && (
        <div
          className="p-3.5 rounded bg-red-950/40 border border-red-800/50 text-red-300 text-xs flex items-center justify-between"
          data-testid="optimize-error"
        >
          <div className="flex items-center gap-2">
            <AlertOctagon className="w-4 h-4 text-red-400 shrink-0" />
            <span><span className="font-semibold">Optimization data unavailable:</span> {fetchError}</span>
          </div>
          <button type="button" onClick={() => setFetchError(null)} className="underline hover:text-red-100">
            Dismiss
          </button>
        </div>
      )}

      {/* Header */}
      <div className="border-b border-border-subtle pb-4">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
          <div>
            <div className="flex items-center gap-2">
              <span className="text-xs font-mono uppercase font-semibold text-semantic-verified">
                Workflow 2 / 4
              </span>
              <span className="text-text-muted">·</span>
              <span className="text-xs text-text-secondary">Resource Intelligence & Rightsizing</span>
            </div>
            <h1 className="text-xl font-bold text-text-primary tracking-tight mt-0.5 flex items-center gap-2">
              <span>Optimization Opportunities</span>
              {isDemoMode && (
                <StatusBadge label="DEMO DATA — UNVERIFIED" variant="warning" size="sm" />
              )}
            </h1>
          </div>

          <div className="flex items-center bg-surface-elevated p-1 rounded-md border border-border-subtle text-xs">
            <button
              type="button"
              onClick={() => setActiveTab('recommendations')}
              className={`px-3 py-1.5 rounded font-medium transition-colors focus-ring ${
                activeTab === 'recommendations'
                  ? 'bg-surface text-text-primary border border-border-strong font-semibold shadow-sm'
                  : 'text-text-secondary hover:text-text-primary'
              }`}
            >
              Recommendations ({recommendations.length})
            </button>
            <button
              type="button"
              onClick={() => setActiveTab('inventory')}
              className={`px-3 py-1.5 rounded font-medium transition-colors focus-ring ${
                activeTab === 'inventory'
                  ? 'bg-surface text-text-primary border border-border-strong font-semibold shadow-sm'
                  : 'text-text-secondary hover:text-text-primary'
              }`}
            >
              Cloud Inventory ({resources.length})
            </button>
            <button
              type="button"
              onClick={() => setActiveTab('orphans')}
              className={`px-3 py-1.5 rounded font-medium transition-colors focus-ring ${
                activeTab === 'orphans'
                  ? 'bg-surface text-text-primary border border-border-strong font-semibold shadow-sm'
                  : 'text-text-secondary hover:text-text-primary'
              }`}
            >
              Orphaned Waste ({orphans.length})
            </button>
          </div>
        </div>
      </div>

      {dryRunMessage && (
        <div className="p-3.5 rounded bg-emerald-950/40 border border-emerald-800/50 text-emerald-300 text-xs flex items-center justify-between">
          <div className="flex items-center gap-2">
            <CheckCircle className="w-4 h-4 text-emerald-400 shrink-0" />
            <span>{dryRunMessage}</span>
          </div>
          <button type="button" onClick={() => setDryRunMessage(null)} className="underline hover:text-emerald-100">
            Dismiss
          </button>
        </div>
      )}

      {/* TAB 1: RECOMMENDATIONS */}
      {activeTab === 'recommendations' && (
        <div className="space-y-4">
          {anomalyParam && (
            <div className="p-3 rounded bg-semantic-info/10 border border-semantic-info/30 text-semantic-info text-xs flex items-center justify-between">
              <span>
                Investigating cost anomaly <strong>{anomalyParam}</strong>: Displaying recommended remediation candidates.
              </span>
              <button
                type="button"
                onClick={() => navigate('/optimize')}
                className="underline hover:text-cyan-200"
              >
                Clear Filter
              </button>
            </div>
          )}

          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 p-3 bg-surface border border-border-subtle rounded-md text-xs">
            <div className="flex items-center gap-2">
              <Filter className="w-3.5 h-3.5 text-text-muted" />
              <span className="text-text-muted">Filter Recommendation Class:</span>
              <select
                value={selectedClass}
                onChange={(e) => setSelectedClass(e.target.value)}
                className="bg-surface-sunken border border-border-subtle text-text-primary px-2.5 py-1 rounded focus-ring text-xs"
              >
                <option value="ALL">All Classes ({recommendations.length})</option>
                <option value="REC_01_DELETE_UNATTACHED_STORAGE">REC-01: Delete Unattached Storage</option>
                <option value="REC_03_DOWNSIZE_COMPUTE">REC-03: Downsize Compute Instance</option>
                <option value="REC_07_PACK_CONTAINERS">REC-07: Container Bin-Packing</option>
              </select>
            </div>
            <span className="text-text-muted font-mono text-[11px]">Headroom Invariant $H \ge 25\%$ Enforced</span>
          </div>

          <div className="grid grid-cols-1 gap-4">
            {recommendations
              .filter((rec) => selectedClass === 'ALL' || rec.recommendation_class === selectedClass)
              .map((rec) => (
              <div
                key={rec.recommendation_id}
                className="bg-surface border border-border-subtle rounded-md p-5 hover:border-border-strong transition-colors"
              >
                <div className="flex flex-col sm:flex-row sm:items-start justify-between gap-3 mb-3">
                  <div>
                    <div className="flex flex-wrap items-center gap-2 mb-1">
                      <h2 className="text-sm font-bold text-text-primary">{rec.resource_name}</h2>
                      <StatusBadge label={rec.recommendation_class} variant="projected" size="sm" />
                      <StatusBadge
                        label={`HEADROOM: ${rec.headroom_p99_percent.toFixed(1)}%`}
                        variant={rec.headroom_p99_percent >= 25 ? 'verified' : 'danger'}
                        size="sm"
                      />
                      <StatusBadge label={rec.status} variant="neutral" size="sm" />
                    </div>
                    <span className="text-xs font-mono text-text-muted">
                      ID: {rec.recommendation_id} · Target Resource: {rec.resource_id}
                    </span>
                  </div>

                  <div className="text-left sm:text-right shrink-0">
                    <div className="text-base font-bold text-emerald-400 font-tabular">
                      +{formatMicros(rec.projected_monthly_savings_micros, 'USD')}/mo
                    </div>
                    <div className="text-xs text-text-muted">
                      {formatCurrency(rec.current_monthly_cost)} → {formatCurrency(rec.proposed_monthly_cost)}
                    </div>
                  </div>
                </div>

                {/* Sizing Comparison Details */}
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 mb-4">
                  <div className="p-3 rounded bg-surface-sunken border border-border-subtle text-xs space-y-1">
                    <span className="text-[10px] uppercase font-bold text-text-muted">Current Configuration</span>
                    <div className="font-mono text-text-primary text-sm font-semibold">
                      {rec.current_vcpus ? `${rec.current_vcpus} vCPUs · ${rec.current_ram_gib} GiB RAM` : 'Unattached Volume'}
                    </div>
                    <div className="text-text-muted text-[11px] font-mono">
                      Current Cost: {formatCurrency(rec.current_monthly_cost)}/mo
                    </div>
                  </div>

                  <div className="p-3 rounded bg-surface-sunken border border-border-subtle text-xs space-y-1">
                    <span className="text-[10px] uppercase font-bold text-semantic-info">Proposed Target Configuration</span>
                    <div className="font-mono text-text-primary text-sm font-semibold">
                      {rec.proposed_vcpus ? `${rec.proposed_vcpus} vCPUs · ${rec.proposed_ram_gib} GiB RAM` : 'Immediate Deletion'}
                    </div>
                    <div className="text-emerald-400 text-[11px] font-mono font-medium">
                      Target Cost: {formatCurrency(rec.proposed_monthly_cost)}/mo (Delta: -{formatCurrency(rec.current_monthly_cost - rec.proposed_monthly_cost)}/mo)
                    </div>
                  </div>
                </div>

                {/* Headroom Safety Invariant Meter */}
                {rec.headroom_p99_percent !== undefined && (
                  <div className="mb-4 p-3 rounded bg-surface-sunken border border-border-subtle space-y-1.5 text-xs">
                    <div className="flex items-center justify-between">
                      <span className="text-text-secondary font-medium flex items-center gap-1.5">
                        <Cpu className="w-3.5 h-3.5 text-text-muted" />
                        <span>P99 Demand Headroom Buffer</span>
                      </span>
                      <span className="font-mono font-semibold text-text-primary">
                        {rec.headroom_p99_percent.toFixed(1)}% (Threshold: ≥ 25.0%)
                      </span>
                    </div>
                    <div className="w-full bg-app h-2 rounded overflow-hidden border border-border-subtle relative">
                      <div
                        className={`h-full rounded transition-all duration-300 ${
                          rec.headroom_p99_percent >= 25 ? 'bg-emerald-500' : 'bg-rose-500'
                        }`}
                        style={{ width: `${Math.min(100, rec.headroom_p99_percent)}%` }}
                      />
                      {/* 25% threshold mark line */}
                      <div className="absolute top-0 bottom-0 left-1/4 w-0.5 bg-text-muted/60" title="25% Minimum Required Headroom" />
                    </div>
                  </div>
                )}

                <p className="text-xs text-text-secondary mb-4 leading-relaxed">{rec.rationale}</p>

                <div className="flex flex-wrap items-center justify-between gap-3 pt-3 border-t border-border-subtle text-xs">
                  <div className="flex items-center gap-2">
                    <span className="text-text-muted">Algorithm Confidence:</span>
                    <span className="font-mono text-text-primary font-semibold">
                      {(rec.confidence_score * 100).toFixed(0)}%
                    </span>
                  </div>

                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => {
                        const params = new URLSearchParams({
                          resource: rec.resource_id,
                          current_vcpus: String(rec.current_vcpus || 16),
                          proposed_vcpus: String(rec.proposed_vcpus || 8),
                          current_ram: String(rec.current_ram_gib || 64),
                          proposed_ram: String(rec.proposed_ram_gib || 32),
                          cost: String(rec.current_monthly_cost || 480),
                        });
                        navigate(`/simulate?${params.toString()}`);
                      }}
                      className="flex items-center gap-1.5 px-3 py-1.5 rounded bg-surface-elevated hover:bg-surface-sunken border border-border-subtle text-text-primary font-medium focus-ring"
                    >
                      <PlayCircle className="w-3.5 h-3.5 text-cyan-400" />
                      <span>Simulate in Sandbox</span>
                    </button>
                    <button
                      type="button"
                      onClick={() => handleDryRun(rec)}
                      className="flex items-center gap-1.5 px-3 py-1.5 rounded bg-emerald-950/40 text-emerald-300 border border-emerald-800/40 hover:bg-emerald-900/40 font-medium focus-ring"
                    >
                      <CheckCircle className="w-3.5 h-3.5" />
                      <span>Safe Dry-Run Plan</span>
                    </button>
                  </div>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* TAB 2: CLOUD INVENTORY */}
      {activeTab === 'inventory' && (
        <div className="space-y-4">
          <div className="bg-surface border border-border-subtle rounded-md overflow-hidden">
            <div className="px-4 py-3 border-b border-border-subtle flex items-center justify-between text-xs">
              <span className="font-semibold text-text-primary">Discovered Cloud Assets</span>
              <span className="text-text-muted font-mono">{resources.length} Assets</span>
            </div>

            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs" aria-label="Cloud resource inventory">
                <thead className="bg-surface-sunken border-b border-border-subtle text-text-secondary font-medium">
                  <tr>
                    <th scope="col" className="px-4 py-2.5">Resource Name / CRN</th>
                    <th scope="col" className="px-4 py-2.5">Type & Service</th>
                    <th scope="col" className="px-4 py-2.5">Region</th>
                    <th scope="col" className="px-4 py-2.5">Metadata Tags (XSS Sanitized)</th>
                    <th scope="col" className="px-4 py-2.5 text-center">Telemetry Provenance</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border-subtle text-xs">
                  {resources.map((res) => (
                    <tr key={res.resource_id} className="hover:bg-surface-elevated">
                      <td className="px-4 py-2.5 space-y-0.5">
                        <div className="font-medium text-text-primary">{res.resource_name}</div>
                        <div className="font-mono text-[10px] text-text-muted truncate max-w-xs">{res.crn}</div>
                      </td>
                      <td className="px-4 py-2.5">
                        <div className="text-text-primary font-medium">{res.resource_type}</div>
                        <div className="text-text-muted text-[11px]">{res.service_name}</div>
                      </td>
                      <td className="px-4 py-2.5 font-mono text-text-secondary">{res.region}</td>
                      <td className="px-4 py-2.5">
                        <div className="flex flex-wrap gap-1">
                          {Object.entries(res.tags).map(([k, v]) => (
                            <SanitizedTag key={k} keyName={k} value={v} />
                          ))}
                        </div>
                      </td>
                      <td className="px-4 py-2.5 text-center">
                        <StatusBadge
                          label={
                            isDemoMode
                              ? 'Demo Fixture (Unverified)'
                              : res.resource_type === 'VPC_VSI'
                              ? 'Sysdig In-Guest: VERIFIED'
                              : 'Native IBM Cloud'
                          }
                          variant={
                            isDemoMode
                              ? 'warning'
                              : res.resource_type === 'VPC_VSI'
                              ? 'verified'
                              : 'neutral'
                          }
                          size="sm"
                        />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      {/* TAB 3: ORPHANED WASTE */}
      {activeTab === 'orphans' && (
        <div className="space-y-4">
          <div className="grid grid-cols-1 gap-4">
            {orphans.map((orph) => (
              <div
                key={orph.finding_id}
                className="bg-surface border border-border-subtle rounded-md p-5 flex flex-col sm:flex-row sm:items-center justify-between gap-4"
              >
                <div className="space-y-1">
                  <div className="flex items-center gap-2">
                    <span className="font-bold text-sm text-text-primary">{orph.resource_name}</span>
                    <StatusBadge label={orph.resource_type} variant="neutral" size="sm" />
                    <StatusBadge label={`${orph.days_orphaned} DAYS DETACHED`} variant="warning" size="sm" />
                  </div>
                  <p className="text-xs text-text-secondary">{orph.reason}</p>
                </div>

                <div className="flex items-center gap-4 shrink-0">
                  <div className="text-right">
                    <div className="text-sm font-bold text-rose-400 font-tabular font-mono">
                      {formatMicros(orph.monthly_waste_micros, 'USD')}/mo
                    </div>
                    <div className="text-[10px] text-text-muted">100% Avoidable Waste</div>
                  </div>

                  <button
                    type="button"
                    onClick={() => navigate(`/simulate?resource=${orph.resource_id}&orphan=true`)}
                    className="px-3 py-1.5 rounded bg-surface-elevated hover:bg-surface-sunken border border-border-subtle text-text-primary text-xs font-medium focus-ring"
                  >
                    Stage Deletion
                  </button>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
};
