import { create } from 'zustand';
import { Organization, User } from '../types';
import { api, setApiAuth } from '../api/client';

interface AuthState {
  isAuthenticated: boolean;
  isRestoring: boolean;
  token: string | null;
  user: User | null;
  activeOrg: Organization | null;
  organizations: Organization[];
  login: (email: string, password: string) => Promise<void>;
  restoreSession: () => Promise<void>;
  logout: () => void;
  setActiveOrg: (org: Organization) => void;
}

export const useAuthStore = create<AuthState>((set, get) => ({
  isAuthenticated: false,
  isRestoring: false,
  token: null,
  user: null,
  activeOrg: null,
  organizations: [],

  login: async (email: string, password: string) => {
    const response = await api.auth.login(email, password);
    const org = response.active_organization || response.organization;
    if (!org?.id) {
      throw new Error('Authentication response missing active organization context.');
    }
    const orgData: Organization = {
      id: org.id,
      name: org.name,
      slug: org.slug,
      base_currency: org.base_currency || (org as any).default_currency || 'USD',
    };
    setApiAuth(response.session_token, orgData.id);
    set({
      isAuthenticated: true,
      isRestoring: false,
      token: response.session_token,
      user: {
        id: response.user.id,
        email: response.user.email,
        display_name: response.user.full_name || response.user.display_name || 'Operator',
        is_active: response.user.is_active ?? true,
      },
      activeOrg: orgData,
      organizations: [orgData],
    });
  },

  restoreSession: async () => {
    set({ isRestoring: true });
    try {
      const session = await api.auth.getSession();
      const org = session.active_organization;
      const orgData: Organization = {
        id: org.id,
        name: org.name,
        slug: org.slug,
        base_currency: org.base_currency || (org as any).default_currency || 'USD',
      };
      setApiAuth(null, orgData.id);
      set({
        isAuthenticated: true,
        isRestoring: false,
        token: null,
        user: {
          id: session.user.id,
          email: session.user.email,
          display_name: (session.user as any).full_name || session.user.display_name || 'Operator',
          is_active: session.user.is_active ?? true,
        },
        activeOrg: orgData,
        organizations: [orgData],
      });
    } catch {
      setApiAuth(null, null);
      set({
        isAuthenticated: false,
        isRestoring: false,
        token: null,
        user: null,
        activeOrg: null,
        organizations: [],
      });
    }
  },

  logout: () => {
    void api.auth.logout().catch(() => {});
    setApiAuth(null, null);
    set({
      isAuthenticated: false,
      isRestoring: false,
      token: null,
      user: null,
      activeOrg: null,
      organizations: [],
    });
  },

  setActiveOrg: (org: Organization) => {
    setApiAuth(get().token, org.id);
    set({ activeOrg: org });
  },
}));

// Listen for global auth expired events
if (typeof window !== 'undefined') {
  let isExpiredHandling = false;
  window.addEventListener('veltrix:auth_expired', () => {
    if (isExpiredHandling) return;
    isExpiredHandling = true;
    setApiAuth(null, null);
    useAuthStore.setState({
      isAuthenticated: false,
      isRestoring: false,
      token: null,
      user: null,
      activeOrg: null,
      organizations: [],
    });
    setTimeout(() => {
      isExpiredHandling = false;
    }, 2000);
  });
}
