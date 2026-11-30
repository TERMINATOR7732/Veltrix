import React from 'react';
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { BrowserRouter } from 'react-router-dom';
import { Login } from '../pages/Login';
import { useAuthStore } from '../auth/useAuthStore';
import { api, getActiveOrgId } from '../api/client';

describe('RC-04 Frontend Auth Security & Fail-Closed Boundaries', () => {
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

  it('rejects invalid credentials without falling back to a mock session or exposing default passwords', async () => {
    vi.spyOn(api.auth, 'login').mockRejectedValue(new Error('Invalid email or password.'));

    render(
      <BrowserRouter>
        <Login />
      </BrowserRouter>
    );

    // No hardcoded default credential hints or quick mock bypass in rendered UI
    expect(screen.queryByText(/Admin@Veltrix2026!/i)).toBeNull();
    expect(screen.queryByText(/Direct Local Workstation Access/i)).toBeNull();

    fireEvent.change(screen.getByLabelText(/Operator Email/i), {
      target: { value: 'ops@veltrix.test' },
    });
    fireEvent.change(screen.getByLabelText(/Passphrase/i), {
      target: { value: 'WrongPassword123!' },
    });
    fireEvent.click(screen.getByRole('button', { name: /Authenticate Operator/i }));

    await waitFor(() => {
      expect(screen.getByTestId('login-error')).toHaveTextContent(/Invalid email or password/i);
    });
    expect(useAuthStore.getState().isAuthenticated).toBe(false);
    expect(useAuthStore.getState().token).toBeNull();
    expect((window as any).__VELTRIX_AUTH__).toBeUndefined();
  });

  it('logout calls backend logout endpoint and clears active org ID and token', async () => {
    const logoutSpy = vi.spyOn(api.auth, 'logout').mockResolvedValue();
    vi.spyOn(api.auth, 'login').mockResolvedValue({
      session_token: 'real-session-token-xyz',
      user: { id: 'u1', email: 'ops@veltrix.test', display_name: 'Ops', is_active: true },
      active_organization: {
        id: 'org-real-123',
        name: 'Real Org',
        slug: 'real-org',
        base_currency: 'USD',
      },
    } as any);

    await useAuthStore.getState().login('ops@veltrix.test', 'ValidPass!2026');
    expect(useAuthStore.getState().isAuthenticated).toBe(true);
    expect(getActiveOrgId()).toBe('org-real-123');

    useAuthStore.getState().logout();
    expect(logoutSpy).toHaveBeenCalledTimes(1);
    expect(useAuthStore.getState().isAuthenticated).toBe(false);
    expect(useAuthStore.getState().token).toBeNull();
    expect(getActiveOrgId()).toBeNull();
  });
});
