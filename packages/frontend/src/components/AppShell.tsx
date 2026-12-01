import React, { useState } from 'react';
import { NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom';
import {
  LayoutDashboard,
  Search,
  Sliders,
  PlayCircle,
  ShieldCheck,
  Database,
  Settings,
  Building2,
  ChevronDown,
  Activity,
  Menu,
  X,
  Compass,
  LogOut,
} from 'lucide-react';
import { useAuthStore } from '../auth/useAuthStore';
import { OfflineBanner } from './OfflineBanner';
import { ErrorBoundary } from './ErrorBoundary';
import { ProductTour } from './ProductTour';

interface NavItem {
  label: string;
  path: string;
  icon: React.ComponentType<{ className?: string }>;
  description: string;
}

const navSections: { title: string; items: NavItem[] }[] = [
  {
    title: 'WORKSTATION',
    items: [
      {
        label: 'Command Center',
        path: '/overview',
        icon: LayoutDashboard,
        description: 'Executive KPIs, run-rate, active anomalies',
      },
      {
        label: 'Investigate',
        path: '/investigate',
        icon: Search,
        description: 'OLAP cost explorer, anomalies & forecasts',
      },
      {
        label: 'Optimize',
        path: '/optimize',
        icon: Sliders,
        description: 'Resource inventory, idle waste & rightsizing',
      },
      {
        label: 'Simulate',
        path: '/simulate',
        icon: PlayCircle,
        description: 'Counterfactual sandbox & bin-packing',
      },
      {
        label: 'Verify',
        path: '/verify',
        icon: ShieldCheck,
        description: 'Causal attribution & cryptographic ledger',
      },
    ],
  },
  {
    title: 'PLATFORM MANAGEMENT',
    items: [
      {
        label: 'Data Sources',
        path: '/datasources',
        icon: Database,
        description: 'FOCUS billing files & ingestion pipeline',
      },
      {
        label: 'Settings',
        path: '/settings',
        icon: Settings,
        description: 'Appliance diagnostics & organizations',
      },
    ],
  },
];

export const AppShell: React.FC = () => {
  const { activeOrg, organizations, setActiveOrg, user, isDemoMode, logout } = useAuthStore();
  const [isOrgDropdownOpen, setIsOrgDropdownOpen] = useState(false);
  const [isMobileMenuOpen, setIsMobileMenuOpen] = useState(false);
  const [isTourOpen, setIsTourOpen] = useState(false);
  const [tourStepIndex, setTourStepIndex] = useState(0);
  const location = useLocation();
  const navigate = useNavigate();

  const handleStartTour = () => {
    setIsTourOpen(true);
    setTourStepIndex(0);
  };

  const handleExitSession = () => {
    logout();
    navigate('/login');
  };

  return (
    <div className="min-h-screen bg-app flex flex-col font-sans selection:bg-semantic-info/20">
      <OfflineBanner />

      {/* Top Application Header */}
      <header className="h-14 border-b border-border-subtle bg-surface px-4 flex items-center justify-between sticky top-0 z-40">
        <div className="flex items-center gap-3">
          <button
            type="button"
            onClick={() => setIsMobileMenuOpen(!isMobileMenuOpen)}
            className="md:hidden p-1.5 text-text-secondary hover:text-text-primary rounded focus-ring"
            aria-label="Toggle navigation menu"
          >
            {isMobileMenuOpen ? <X className="w-5 h-5" /> : <Menu className="w-5 h-5" />}
          </button>

          <div className="flex items-center gap-2.5">
            <div className="w-7 h-7 rounded bg-semantic-info/10 border border-semantic-info/30 flex items-center justify-center shrink-0">
              <span className="text-sm font-bold text-semantic-info">V</span>
            </div>
            <div className="flex flex-col">
              <span className="text-sm font-bold tracking-tight text-text-primary">VELTRIX</span>
              <span className="hidden sm:inline text-[10px] text-text-muted -mt-0.5 tracking-wider uppercase font-medium">
                Engineer Efficiency.
              </span>
            </div>
          </div>

          <div className="hidden sm:block h-4 w-px bg-border-subtle mx-2" />

          {/* Organization Tenant Badge or Switcher */}
          {organizations.length > 1 ? (
            <div className="relative min-w-0 hidden sm:block">
              <button
                type="button"
                onClick={() => setIsOrgDropdownOpen(!isOrgDropdownOpen)}
                className="flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium rounded bg-surface-elevated hover:bg-surface-sunken border border-border-subtle text-text-primary focus-ring transition-colors max-w-[160px] sm:max-w-[220px]"
                aria-haspopup="listbox"
                aria-expanded={isOrgDropdownOpen}
                aria-label="Select organization context"
              >
                <Building2 className="w-3.5 h-3.5 text-semantic-info shrink-0" aria-hidden="true" />
                <span className="font-semibold truncate">{activeOrg?.name || 'Default Organization'}</span>
                <span className="text-text-muted text-[10px] font-mono shrink-0 hidden sm:inline">[{activeOrg?.base_currency || 'USD'}]</span>
                <ChevronDown className="w-3.5 h-3.5 text-text-muted shrink-0" aria-hidden="true" />
              </button>

              {isOrgDropdownOpen && (
                <div
                  role="listbox"
                  className="absolute left-0 mt-1 w-64 rounded-md bg-surface-elevated border border-border-strong shadow-2xl p-1 z-50 text-xs"
                >
                  <div className="px-2 py-1.5 text-[10px] uppercase font-semibold text-text-muted border-b border-border-subtle mb-1">
                    Available Organizations
                  </div>
                  {organizations.map((org) => (
                    <button
                      key={org.id}
                      type="button"
                      onClick={() => {
                        setActiveOrg(org);
                        setIsOrgDropdownOpen(false);
                      }}
                      role="option"
                      aria-selected={activeOrg?.id === org.id}
                      className={`w-full text-left px-2 py-1.5 rounded flex items-center justify-between transition-colors ${
                        activeOrg?.id === org.id
                          ? 'bg-semantic-info/10 text-semantic-info font-medium'
                          : 'text-text-primary hover:bg-surface-sunken'
                      }`}
                    >
                      <span className="truncate">{org.name}</span>
                      <span className="font-mono text-text-muted text-[10px]">{org.base_currency}</span>
                    </button>
                  ))}
                </div>
              )}
            </div>
          ) : (
            <div className="hidden sm:flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium rounded bg-surface-sunken border border-border-subtle text-text-primary max-w-[240px]">
              <Building2 className="w-3.5 h-3.5 text-semantic-info shrink-0" aria-hidden="true" />
              <span className="font-semibold truncate">{activeOrg?.name || 'Default Organization'}</span>
              <span className="text-text-muted text-[10px] font-mono shrink-0">[{activeOrg?.base_currency || 'USD'}]</span>
            </div>
          )}
        </div>

        {/* Right Header Controls */}
        <div className="flex items-center gap-3 text-xs">
          {/* Product Tour Trigger Button */}
          <button
            type="button"
            onClick={handleStartTour}
            className="flex items-center gap-1.5 px-2.5 py-1 rounded bg-cyan-950/40 text-cyan-300 border border-cyan-800/50 hover:bg-cyan-900/40 text-xs font-semibold focus-ring transition-colors shadow-sm"
            title="Start guided interactive product tour"
            aria-label="Start guided product tour"
          >
            <Compass className="w-3.5 h-3.5 text-cyan-400" />
            <span className="hidden sm:inline">Product Tour</span>
          </button>

          {/* Appliance Status Indicator */}
          {isDemoMode ? (
            <div
              className="flex items-center gap-1.5 px-2 py-0.5 rounded bg-cyan-950/60 border border-cyan-700/60 text-cyan-300"
              title="Static Demo Preview active - running on GitHub Pages without local daemon"
            >
              <Compass className="w-3.5 h-3.5 text-cyan-400" aria-hidden="true" />
              <span className="hidden md:inline font-medium">Demo Preview Mode</span>
            </div>
          ) : (
            <div
              className="flex items-center gap-1.5 px-2 py-0.5 rounded bg-emerald-950/40 border border-emerald-800/40 text-emerald-400"
              title="Local daemon healthy and connected"
            >
              <Activity className="w-3.5 h-3.5 animate-pulse" aria-hidden="true" />
              <span className="hidden md:inline font-medium">Local Daemon: Connected</span>
            </div>
          )}

          {/* User Profile Pill & Exit Control */}
          <div className="flex items-center gap-2 pl-2 border-l border-border-subtle">
            <div className="w-6 h-6 rounded-full bg-surface-elevated border border-border-strong flex items-center justify-center text-[10px] font-bold text-text-primary">
              {user?.display_name?.charAt(0) || 'O'}
            </div>
            <span className="hidden lg:inline text-text-secondary truncate max-w-[140px]">
              {user?.display_name || 'Operator'}
            </span>
            <button
              type="button"
              onClick={handleExitSession}
              className="p-1 rounded text-text-muted hover:text-text-primary hover:bg-surface-elevated focus-ring transition-colors"
              title={isDemoMode ? 'Exit Static Demo Preview' : 'Sign Out'}
              aria-label={isDemoMode ? 'Exit Static Demo Preview' : 'Sign Out'}
            >
              <LogOut className="w-3.5 h-3.5" aria-hidden="true" />
            </button>
          </div>
        </div>
      </header>

      {/* Static Demo Preview Banner */}
      {isDemoMode && (
        <aside
          aria-label="Static demo preview notice"
          data-testid="static-demo-banner"
          className="bg-cyan-950/90 border-b border-cyan-700/60 text-cyan-200 px-4 py-2.5 text-xs flex flex-col sm:flex-row items-start sm:items-center justify-between gap-2 z-30"
        >
          <div className="flex items-center gap-2">
            <Compass className="w-4 h-4 text-cyan-400 shrink-0" aria-hidden="true" />
            <div>
              <span className="font-semibold text-cyan-100">Static Demo Preview (Deterministic Fictional Fixtures):</span>{' '}
              <span>
                Exploring read-only frontend showcase with bundled demonstration data. Simulated estimates are not verified realized savings. Live FOCUS ingestion, SCM verification, and Ed25519 signing require the local Veltrix daemon.
              </span>
            </div>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={handleStartTour}
              className="px-2.5 py-1 rounded bg-cyan-900/80 hover:bg-cyan-800/80 text-cyan-100 border border-cyan-600/60 text-xs font-semibold focus-ring transition-colors"
            >
              Take Product Tour
            </button>
            <a
              href="https://github.com/TERMINATOR7732/Veltrix"
              target="_blank"
              rel="noopener noreferrer"
              className="px-2.5 py-1 rounded bg-surface-elevated hover:bg-surface-sunken text-text-primary border border-border-subtle text-xs font-medium focus-ring transition-colors"
            >
              GitHub Repository
            </a>
            <button
              type="button"
              onClick={handleExitSession}
              data-testid="exit-demo-btn"
              className="px-2.5 py-1 rounded bg-rose-950/60 hover:bg-rose-900/60 text-rose-200 border border-rose-700/60 text-xs font-semibold focus-ring transition-colors inline-flex items-center gap-1"
            >
              <LogOut className="w-3 h-3" aria-hidden="true" />
              <span>Exit Demo Mode</span>
            </button>
          </div>
        </aside>
      )}

      {/* Guided Product Tour Modal Overlay */}
      <ProductTour
        isOpen={isTourOpen}
        onClose={() => setIsTourOpen(false)}
        currentStepIndex={tourStepIndex}
        onStepChange={setTourStepIndex}
      />

      {/* Main Layout Container */}
      <div className="flex-1 flex overflow-hidden">
        {/* Navigation Sidebar (Desktop & Tablet) */}
        <nav
          aria-label="Primary product navigation"
          className={`w-60 bg-surface border-r border-border-subtle flex flex-col justify-between shrink-0 transition-transform duration-200 z-30 ${
            isMobileMenuOpen ? 'fixed inset-y-14 left-0' : 'hidden md:flex'
          }`}
        >
          <div className="p-3 space-y-6 overflow-y-auto">
            {navSections.map((section) => (
              <div key={section.title} className="space-y-1">
                <div className="px-2 pb-1 text-[10px] font-semibold tracking-wider text-text-muted uppercase">
                  {section.title}
                </div>
                {section.items.map((item) => {
                  const Icon = item.icon;
                  const isActive =
                    item.path === '/overview'
                      ? location.pathname === '/' || location.pathname === '/overview'
                      : location.pathname.startsWith(item.path);

                  return (
                    <NavLink
                      key={item.path}
                      to={item.path}
                      onClick={() => setIsMobileMenuOpen(false)}
                      className={`flex items-center gap-2.5 px-2.5 py-2 rounded-md text-xs font-medium transition-colors focus-ring ${
                        isActive
                          ? 'bg-semantic-info/15 text-semantic-info border border-semantic-info/30 font-semibold'
                          : 'text-text-secondary hover:text-text-primary hover:bg-surface-elevated'
                      }`}
                    >
                      <Icon className="w-4 h-4 shrink-0" />
                      <div className="flex flex-col truncate">
                        <span>{item.label}</span>
                      </div>
                    </NavLink>
                  );
                })}
              </div>
            ))}
          </div>

          {/* Bottom Sidebar Status */}
          <div className="p-3 border-t border-border-subtle text-[11px] text-text-muted flex flex-col gap-1 bg-surface-sunken">
            <div className="flex justify-between items-center">
              <span>Environment:</span>
              <span className="font-mono text-text-secondary">{isDemoMode ? 'static-demo' : 'local-first'}</span>
            </div>
            <div className="flex justify-between items-center">
              <span>Budget:</span>
              <span className="font-mono text-emerald-400 font-semibold">₹0 strictly</span>
            </div>
          </div>
        </nav>

        {/* Primary Content Viewport */}
        <main
          id="main-content"
          tabIndex={-1}
          className="flex-1 overflow-y-auto overflow-x-hidden bg-app p-4 sm:p-6 lg:p-8 outline-none min-w-0"
        >
          <div className="max-w-7xl mx-auto space-y-6">
            <ErrorBoundary>
              <Outlet />
            </ErrorBoundary>
          </div>
        </main>
      </div>

      {/* Mandatory IBM Legal Trademark Disclaimer Footer */}
      <footer className="border-t border-border-subtle bg-surface px-4 py-3 text-center text-xs text-text-muted">
        <div className="max-w-5xl mx-auto flex flex-col sm:flex-row items-center justify-between gap-2">
          <p className="text-[11px] leading-relaxed text-text-secondary text-left sm:text-center">
            IBM Cloud® is a registered trademark of International Business Machines Corporation. Veltrix is an independent software tool and is not affiliated with, endorsed by, or sponsored by IBM.
          </p>
          <div className="shrink-0 text-[10px] font-mono text-text-muted">
            Release: MS-10 Production Certified · ₹0 Budget
          </div>
        </div>
      </footer>
    </div>
  );
};
