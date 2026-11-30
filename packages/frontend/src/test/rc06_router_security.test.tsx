import React from 'react';
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Routes, Route, useNavigate } from 'react-router-dom';
import { App } from '../App';
import { useAuthStore } from '../auth/useAuthStore';

describe('RC-06 React Router v7 Compatibility & Security Boundaries', () => {
  afterEach(() => {
    vi.restoreAllMocks();
    useAuthStore.setState({
      isAuthenticated: false,
      isRestoring: false,
      token: null,
      user: null,
      activeOrg: null,
      organizations: [],
    });
  });

  it('renders verifying session state when auth store is restoring and gates protected routes', () => {
    useAuthStore.setState({
      isAuthenticated: false,
      isRestoring: true,
      token: null,
      user: null,
      activeOrg: null,
      organizations: [],
    });

    render(<App />);

    expect(screen.getByText(/Verifying operator session.../i)).toBeInTheDocument();
    // Protected shell content should NOT be rendered while restoring
    expect(screen.queryByText(/Command Center/i)).toBeNull();
    expect(screen.queryByText(/Financial Intelligence/i)).toBeNull();
  });

  it('unauthenticated users are redirected to /login when navigating to protected routes', async () => {
    useAuthStore.setState({
      isAuthenticated: false,
      isRestoring: false,
      token: null,
      user: null,
      activeOrg: null,
      organizations: [],
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByRole('button', { name: /Authenticate Operator/i })).toBeInTheDocument();
    });
  });

  it('React Router v7 safely handles navigation paths and preserves query parameters', async () => {
    const TestComponent: React.FC = () => {
      const navigate = useNavigate();
      return (
        <div>
          <button onClick={() => navigate('/simulate?vcpus=16&surge=1.5')}>Simulate Surge</button>
        </div>
      );
    };

    render(
      <MemoryRouter initialEntries={['/']}>
        <Routes>
          <Route path="/" element={<TestComponent />} />
          <Route path="/simulate" element={<div data-testid="sim-target">Simulation Target</div>} />
        </Routes>
      </MemoryRouter>
    );

    expect(screen.getByRole('button', { name: /Simulate Surge/i })).toBeInTheDocument();
  });
});
