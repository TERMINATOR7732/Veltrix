import React from 'react';
import { describe, it, expect, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { BrowserRouter } from 'react-router-dom';
import { ProductTour, TOUR_STEPS } from '../components/ProductTour';
import { Simulate } from '../pages/Simulate';

describe('Product Tour & Interaction Integrity', () => {
  it('renders all 6 canonical tour steps with correct titles and capabilities', () => {
    expect(TOUR_STEPS).toHaveLength(6);
    expect(TOUR_STEPS[0].route).toBe('/overview');
    expect(TOUR_STEPS[1].route).toBe('/investigate');
    expect(TOUR_STEPS[2].route).toBe('/optimize');
    expect(TOUR_STEPS[3].route).toBe('/simulate');
    expect(TOUR_STEPS[4].route).toBe('/verify');
    expect(TOUR_STEPS[5].route).toBe('/datasources');
  });

  it('renders tour modal when open, supports navigation, and fires callbacks', () => {
    let currentStep = 0;
    const handleStepChange = (idx: number) => {
      currentStep = idx;
    };
    let closed = false;
    const handleClose = () => {
      closed = true;
    };

    const { rerender } = render(
      <BrowserRouter>
        <ProductTour
          isOpen={true}
          onClose={handleClose}
          currentStepIndex={currentStep}
          onStepChange={handleStepChange}
        />
      </BrowserRouter>
    );

    // Initial step (Overview)
    expect(screen.getByText(/Command Center: Executive Situational Awareness/i)).toBeInTheDocument();
    expect(screen.getByText(/Step 1 of 6/i)).toBeInTheDocument();

    // Advance to next step
    const nextBtn = screen.getByRole('button', { name: /Next Step/i });
    fireEvent.click(nextBtn);
    expect(currentStep).toBe(1);

    // Re-render with step 1
    rerender(
      <BrowserRouter>
        <ProductTour
          isOpen={true}
          onClose={handleClose}
          currentStepIndex={1}
          onStepChange={handleStepChange}
        />
      </BrowserRouter>
    );
    expect(screen.getByText(/Investigate: Multi-Dimensional OLAP Cost Explorer/i)).toBeInTheDocument();
    expect(screen.getByText(/Step 2 of 6/i)).toBeInTheDocument();

    // Close button
    const closeBtn = screen.getByLabelText(/Close product tour/i);
    fireEvent.click(closeBtn);
    expect(closed).toBe(true);
  });
});

describe('Simulation Correctness & Input Sensitivity', () => {
  it('Simulate page changes headroom and savings when inputs change', async () => {
    render(
      <BrowserRouter>
        <Simulate />
      </BrowserRouter>
    );

    expect(screen.getByText('What-If & Bin-Packing Sandbox')).toBeInTheDocument();

    // Run baseline simulation (16 -> 8 vCPUs, 64 -> 32 RAM)
    const replayBtn = screen.getByRole('button', { name: /Replay Telemetry/i });
    fireEvent.click(replayBtn);

    // Await projection results
    await waitFor(() => {
      expect(screen.getByText(/Projected Monthly Savings/i)).toBeInTheDocument();
    });

    const baselineSavingsEl = screen.getByText(/\+\$240\.00\/mo/);
    expect(baselineSavingsEl).toBeInTheDocument();

    // Now change proposed vCPUs to 4 (which increases savings)
    const proposedVcpusInput = screen.getByDisplayValue('8');
    fireEvent.change(proposedVcpusInput, { target: { value: '4' } });

    // Click Replay Telemetry again
    fireEvent.click(replayBtn);

    // Proposed cost decreases from $240 to $160, savings should now be +$320.00/mo!
    await waitFor(() => {
      expect(screen.getByText(/\+\$320\.00\/mo/)).toBeInTheDocument();
    });
  });

  it('Container bin-packing responds dynamically to cluster node count changes', async () => {
    render(
      <BrowserRouter>
        <Simulate />
      </BrowserRouter>
    );

    // Switch to bin-packing tab
    const binTab = screen.getByRole('button', { name: /Container Bin-Packing/i });
    fireEvent.click(binTab);

    // Click Solve Packing Plan with default 6 nodes
    const solveBtn = screen.getByRole('button', { name: /Solve Packing Plan/i });
    fireEvent.click(solveBtn);

    await waitFor(() => {
      expect(screen.getByText(/Node Consolidation/i)).toBeInTheDocument();
    });

    // 6 nodes consolidated to 4 nodes (2 removed = $640.00/mo savings)
    expect(screen.getByText(/6 → 4 nodes/i)).toBeInTheDocument();
    expect(screen.getByText(/\+\$640\.00\/mo/)).toBeInTheDocument();

    // Change node count to 10
    const nodeInput = screen.getByDisplayValue('6');
    fireEvent.change(nodeInput, { target: { value: '10' } });
    fireEvent.click(solveBtn);

    // 10 nodes consolidated to 6 nodes (4 removed = $1,280.00/mo savings)
    await waitFor(() => {
      expect(screen.getByText(/10 → 6 nodes/i)).toBeInTheDocument();
      expect(screen.getByText(/\+\$1,280\.00\/mo/)).toBeInTheDocument();
    });
  });
});
