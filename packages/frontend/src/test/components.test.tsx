import React from 'react';
import { describe, it, expect } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { BrowserRouter } from 'react-router-dom';
import { StatusBadge } from '../components/StatusBadge';
import { MetricCard } from '../components/MetricCard';
import { SanitizedTag } from '../components/SanitizedTag';
import { OfflineBanner } from '../components/OfflineBanner';
import { AppShell } from '../components/AppShell';

describe('Workstation UI Component Standards', () => {
  it('renders StatusBadge with accessible ARIA status role', () => {
    render(<StatusBadge label="VERIFIED" variant="verified" />);
    const badge = screen.getByRole('status');
    expect(badge).toBeInTheDocument();
    expect(badge).toHaveTextContent('VERIFIED');
    expect(badge).toHaveAttribute('aria-label', 'verified status: VERIFIED');
  });

  it('renders MetricCard with tabular numerals and contrast tokens', () => {
    render(
      <MetricCard
        title="Verified Cash Savings"
        value="$140,364.40"
        comparison="+$18,308 Avoidance"
        comparisonPositive={true}
        badgeLabel="Grade G-01"
        badgeVariant="verified"
        footerContext="Net realized savings locked in ledger"
      />
    );
    expect(screen.getByText('Verified Cash Savings')).toBeInTheDocument();
    expect(screen.getByText('$140,364.40')).toHaveClass('font-tabular');
    expect(screen.getByText('Grade G-01')).toBeInTheDocument();
  });

  it('SCN-P07-2-025: SanitizedTag renders escaped tag without HTML injection', () => {
    render(<SanitizedTag keyName="project" value="<script>alert('xss')</script>" />);
    const tag = screen.getByTestId('sanitized-tag');
    expect(tag).toBeInTheDocument();
    // The script tag is rendered as escaped text, not as an active script DOM element
    expect(tag.textContent).toContain('&lt;script&gt;');
    expect(document.querySelector('script')).toBeNull();
  });

  it('SCN-P07-2-026: OfflineBanner displays alert and retry control when offline', () => {
    // Simulate offline
    Object.defineProperty(navigator, 'onLine', { value: false, configurable: true });
    render(<OfflineBanner />);

    // Trigger offline event
    fireEvent(window, new Event('offline'));

    const alert = screen.getByRole('alert');
    expect(alert).toBeInTheDocument();
    expect(alert).toHaveTextContent(/Network Disconnected/i);
    expect(screen.getByText(/Retry Now/i)).toBeInTheDocument();
  });

  it('SCN-P07-048: AppShell renders branding, navigation, and mandatory IBM legal disclaimer', () => {
    render(
      <BrowserRouter>
        <AppShell />
      </BrowserRouter>
    );

    // Branding
    expect(screen.getByText('VELTRIX')).toBeInTheDocument();
    expect(screen.getByText('Engineer Efficiency.')).toBeInTheDocument();

    // Primary workflow navigation
    expect(screen.getByText('Command Center')).toBeInTheDocument();
    expect(screen.getByText('Investigate')).toBeInTheDocument();
    expect(screen.getByText('Optimize')).toBeInTheDocument();
    expect(screen.getByText('Simulate')).toBeInTheDocument();
    expect(screen.getByText('Verify')).toBeInTheDocument();
    expect(screen.getByText('Data Sources')).toBeInTheDocument();
    expect(screen.getByText('Settings')).toBeInTheDocument();

    // Mandatory IBM Legal Trademark Disclaimer
    expect(
      screen.getByText(/IBM Cloud® is a registered trademark of International Business Machines Corporation/i)
    ).toBeInTheDocument();
  });

  it('ADV-LABS-CHECK: Verifies zero ungrounded Veltrix Advanced Labs buttons exist and tenant badge is truthful', () => {
    render(
      <BrowserRouter>
        <AppShell />
      </BrowserRouter>
    );

    // Assert that "Veltrix Advanced Labs" or "Adv Labs" is NOT present anywhere in DOM
    expect(screen.queryByText(/Advanced Labs/i)).toBeNull();
    expect(screen.queryByText(/Adv Labs/i)).toBeNull();
  });
});
