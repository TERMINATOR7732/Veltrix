import React, { useEffect, useCallback } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  X,
  ChevronRight,
  ChevronLeft,
  Compass,
  CheckCircle,
  LayoutDashboard,
  Search,
  Sliders,
  PlayCircle,
  ShieldCheck,
  Database,
} from 'lucide-react';

export interface ProductTourProps {
  isOpen: boolean;
  onClose: () => void;
  currentStepIndex: number;
  onStepChange: (index: number) => void;
}

export interface TourStep {
  title: string;
  badge: string;
  workflowStage: string;
  route: string;
  icon: React.ComponentType<{ className?: string }>;
  description: string;
  keyCapabilities: string[];
}

export const TOUR_STEPS: TourStep[] = [
  {
    title: 'Command Center: Executive Situational Awareness',
    badge: 'Executive KPIs',
    workflowStage: 'Fleet Overview',
    route: '/overview',
    icon: LayoutDashboard,
    description:
      'Provides a high-level command view of your IBM Cloud estate. Monitor month-to-date run-rate, projected month-end spend, econometrically verified cash savings, active anomaly alerts, and real-time cryptographic audit log status.',
    keyCapabilities: [
      'Micro-USD integer financial metrics (MTD spend and month-end forecast)',
      'Realized cash savings vs cost avoidance distinction',
      '14-day post-intervention spend velocity trajectory',
      'Live append-only ledger cryptographic block status',
    ],
  },
  {
    title: 'Investigate: Multi-Dimensional OLAP Cost Explorer',
    badge: 'Workflow 1 / 4',
    workflowStage: 'Investigate',
    route: '/investigate',
    icon: Search,
    description:
      'Explore normalized FOCUS 1.2 billing datasets across Services, Regions, and Accounts. Detect cost spikes with non-parametric CUSUM anomaly detection and forecast future expenditures with ARIMA and Holt-Winters econometric models.',
    keyCapabilities: [
      'FOCUS 1.2 cost-basis toggles (Effective, Billed, and Unblended List Cost)',
      'Statistical CUSUM anomaly detection with Z-score materiality ($/day)',
      '30-day econometric spend forecasting with 80% and 95% confidence intervals',
      'One-click conversion of verified anomalies into rightsizing recommendations',
    ],
  },
  {
    title: 'Optimize: Resource Intelligence & Rightsizing Heuristics',
    badge: 'Workflow 2 / 4',
    workflowStage: 'Optimize',
    route: '/optimize',
    icon: Sliders,
    description:
      'Audit provisioned IBM Cloud resources for unattached storage, idle IPs, and underutilized instances. Evaluate 10 deterministic rightsizing recommendation classes (REC-01 to REC-10) with P99 headroom safety guarantees.',
    keyCapabilities: [
      '10 canonical recommendation classes covering compute, storage, network, and containers',
      'Mandatory Headroom Invariant ($H \\ge 25\%$) preventing service saturation',
      'In-guest memory telemetry provenance tracking (Sysdig vs Native Cloud)',
      '14-day hysteresis suppression preventing oscillation on bursty workloads',
    ],
  },
  {
    title: 'Simulate: Counterfactual Simulation & Bin-Packing Sandbox',
    badge: 'Workflow 3 / 4',
    workflowStage: 'Simulate',
    route: '/simulate',
    icon: PlayCircle,
    description:
      'Test infrastructure transformations before touching production. Replay historical utilization telemetry through parametric sensitivity sliders (vCPUs, RAM, Surge Multipliers) and optimize Kubernetes worker clusters with lexicographic bin-packing (BFD-Lex) under zero cloud mutation.',
    keyCapabilities: [
      'Deterministic historical utilization replay with Extreme Value Theory (EVT) modeling',
      'Parametric surge demand multiplier tuning (1.0x to 3.0x stress testing)',
      'BFD-Lex container bin-packing enforcing Pod Anti-Affinity and PDB drain budgets',
      'Bit-reproducible SHA-256 evidence manifest digests for zero-drift auditability',
    ],
  },
  {
    title: 'Verify: Scientific Savings Verification & Cryptographic Ledger',
    badge: 'Workflow 4 / 4',
    workflowStage: 'Verify',
    route: '/verify',
    icon: ShieldCheck,
    description:
      'Eliminate disputed FinOps claims. Apply causal inference econometric methodologies (Synthetic Control Method & Difference-in-Differences) with a 16-component financial variance bridge and immutable Ed25519 signed audit trail checkpoints.',
    keyCapabilities: [
      'Rigorous 4-tier savings taxonomy: Simulated, Estimated, Verified, and Realized',
      'Synthetic Control Method (SCM) with donor pool $J \\ge 19$ and RMSPE validation',
      '16-component micro-USD financial conservation bridge reconciling gross to net cash',
      'Tamper-evident length-prefixed binary block framing (`VELTRIX-LEDGER-V1`)',
    ],
  },
  {
    title: 'Data Sources: Ingress Lakehouse & Platform Health',
    badge: 'Platform Administration',
    workflowStage: 'Data Sources & Settings',
    route: '/datasources',
    icon: Database,
    description:
      'Manage high-throughput FOCUS 1.2 CSV ingestion pipelines into the embedded DuckDB columnar lakehouse. Validate schema compliance, inspect runtime diagnostics, and maintain a strictly verified ₹0 open-source budget.',
    keyCapabilities: [
      'FOCUS 1.2 CSV ingestion with UUID-v5 deterministic deduplication',
      'Embedded in-memory DuckDB columnar lakehouse with zero external cloud dependencies',
      'Strict local-first architecture with zero proprietary external API calls',
      'Permissive open-source supply chain with verified ₹0 cloud infrastructure cost',
    ],
  },
];

export const ProductTour: React.FC<ProductTourProps> = ({
  isOpen,
  onClose,
  currentStepIndex,
  onStepChange,
}) => {
  const navigate = useNavigate();
  const step = TOUR_STEPS[currentStepIndex] || TOUR_STEPS[0];
  const StepIcon = step.icon;

  const handleNext = useCallback(() => {
    if (currentStepIndex < TOUR_STEPS.length - 1) {
      const nextIndex = currentStepIndex + 1;
      onStepChange(nextIndex);
      navigate(TOUR_STEPS[nextIndex].route);
    } else {
      localStorage.setItem('veltrix_tour_completed', 'true');
      onClose();
    }
  }, [currentStepIndex, onStepChange, navigate, onClose]);

  const handleBack = useCallback(() => {
    if (currentStepIndex > 0) {
      const prevIndex = currentStepIndex - 1;
      onStepChange(prevIndex);
      navigate(TOUR_STEPS[prevIndex].route);
    }
  }, [currentStepIndex, onStepChange, navigate]);

  const handleJumpToStep = (index: number) => {
    onStepChange(index);
    navigate(TOUR_STEPS[index].route);
  };

  // Keyboard navigation
  useEffect(() => {
    if (!isOpen) return;

    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        onClose();
      } else if (e.key === 'ArrowRight') {
        handleNext();
      } else if (e.key === 'ArrowLeft') {
        handleBack();
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isOpen, handleNext, handleBack, onClose]);

  if (!isOpen) return null;

  const progressPercent = Math.round(((currentStepIndex + 1) / TOUR_STEPS.length) * 100);

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="tour-dialog-title"
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/80 backdrop-blur-sm"
    >
      <div className="bg-surface border border-border-strong rounded-lg shadow-2xl max-w-2xl w-full flex flex-col overflow-hidden text-xs">
        {/* Top Header Bar */}
        <div className="bg-surface-elevated px-5 py-3.5 border-b border-border-subtle flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <div className="w-6 h-6 rounded bg-cyan-950/60 border border-cyan-800/60 flex items-center justify-center text-cyan-400">
              <Compass className="w-3.5 h-3.5" />
            </div>
            <div>
              <span className="text-xs font-bold text-text-primary uppercase tracking-wide">
                Veltrix Guided Product Tour
              </span>
              <span className="text-[10px] text-text-muted ml-2 font-mono">
                Step {currentStepIndex + 1} of {TOUR_STEPS.length}
              </span>
            </div>
          </div>

          <button
            type="button"
            onClick={onClose}
            className="p-1 rounded text-text-muted hover:text-text-primary hover:bg-surface-sunken focus-ring transition-colors"
            aria-label="Close product tour"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Progress Bar */}
        <div className="w-full bg-surface-sunken h-1 overflow-hidden">
          <div
            className="bg-cyan-400 h-full transition-all duration-300"
            style={{ width: `${progressPercent}%` }}
          />
        </div>

        {/* Step Navigation Pill Indicator */}
        <div className="px-5 py-2.5 bg-surface-sunken border-b border-border-subtle flex items-center justify-between gap-1 overflow-x-auto">
          {TOUR_STEPS.map((s, idx) => {
            const isCurrent = idx === currentStepIndex;
            const isCompleted = idx < currentStepIndex;

            return (
              <button
                key={s.route}
                type="button"
                onClick={() => handleJumpToStep(idx)}
                className={`flex items-center gap-1.5 px-2.5 py-1 rounded text-[11px] font-medium transition-colors shrink-0 ${
                  isCurrent
                    ? 'bg-cyan-950/60 text-cyan-300 border border-cyan-800/60 font-semibold'
                    : isCompleted
                    ? 'text-emerald-400 hover:bg-surface-elevated'
                    : 'text-text-muted hover:text-text-secondary'
                }`}
              >
                {isCompleted ? (
                  <CheckCircle className="w-3 h-3 text-emerald-400 shrink-0" />
                ) : (
                  <span className="w-3.5 h-3.5 rounded-full bg-surface-elevated flex items-center justify-center text-[9px] font-mono">
                    {idx + 1}
                  </span>
                )}
                <span className="truncate">{s.workflowStage}</span>
              </button>
            );
          })}
        </div>

        {/* Modal Main Content */}
        <div className="p-6 space-y-4">
          <div className="flex items-start justify-between gap-4">
            <div className="space-y-1">
              <div className="flex items-center gap-2">
                <span className="text-[10px] font-mono uppercase font-bold text-cyan-400 bg-cyan-950/40 px-2 py-0.5 rounded border border-cyan-800/40">
                  {step.badge}
                </span>
                <span className="text-text-muted text-[10px]">Route: {step.route}</span>
              </div>
              <h2 id="tour-dialog-title" className="text-base font-bold text-text-primary tracking-tight">
                {step.title}
              </h2>
            </div>

            <div className="w-10 h-10 rounded-md bg-surface-elevated border border-border-subtle flex items-center justify-center text-cyan-400 shrink-0">
              <StepIcon className="w-5 h-5" />
            </div>
          </div>

          <p className="text-xs text-text-secondary leading-relaxed">{step.description}</p>

          <div className="p-3.5 rounded bg-surface-sunken border border-border-subtle space-y-2">
            <span className="text-[10px] uppercase font-bold text-text-muted block">
              Core FinOps Capabilities in this Stage:
            </span>
            <ul className="space-y-1.5">
              {step.keyCapabilities.map((cap) => (
                <li key={cap} className="flex items-start gap-2 text-text-primary">
                  <span className="text-cyan-400 mt-0.5">▪</span>
                  <span>{cap}</span>
                </li>
              ))}
            </ul>
          </div>
        </div>

        {/* Modal Footer Controls */}
        <div className="px-5 py-3.5 bg-surface-elevated border-t border-border-subtle flex items-center justify-between">
          <button
            type="button"
            onClick={onClose}
            className="text-xs text-text-muted hover:text-text-primary transition-colors focus-ring px-2 py-1"
          >
            Skip Product Tour
          </button>

          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={currentStepIndex === 0}
              onClick={handleBack}
              className="flex items-center gap-1 px-3 py-1.5 rounded bg-surface border border-border-subtle hover:bg-surface-sunken text-text-secondary hover:text-text-primary font-medium focus-ring disabled:opacity-40 disabled:pointer-events-none transition-colors"
            >
              <ChevronLeft className="w-3.5 h-3.5" />
              <span>Back</span>
            </button>

            <button
              type="button"
              onClick={handleNext}
              className="flex items-center gap-1 px-4 py-1.5 rounded bg-cyan-950/60 text-cyan-300 border border-cyan-800/60 hover:bg-cyan-900/60 font-semibold focus-ring transition-colors shadow-sm"
            >
              <span>{currentStepIndex === TOUR_STEPS.length - 1 ? 'Finish Tour' : 'Next Step'}</span>
              <ChevronRight className="w-3.5 h-3.5" />
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};
