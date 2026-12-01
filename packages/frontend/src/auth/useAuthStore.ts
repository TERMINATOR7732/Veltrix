import { create } from 'zustand';
import { Organization, User } from '../types';
import { api, setApiAuth, setDemoMode } from '../api/client';
import { DEMO_ORG, DEMO_USER } from '../demo/demoFixtures';

const DEMO_STORAGE_KEY = 'veltrix_demo_mode';

export function isStaticPagesHost(): boolean {
  return import.meta.env.BASE_URL !== '/' && !import.meta.env.VITE_API_BASE_URL;
}

function readDemoStorageFlag(): boolean {
  if (typeof window === 'undefined') return false;
  try {
    return window.sessionStorage.getItem(DEMO_STORAGE_KEY) === 'true';
  } catch {
    return false;
  }
}

function writeDemoStorageFlag(enabled: boolean): void {
  if (typeof window === 'undefined') return;
  try {
    if (enabled) {
      window.sessionStorage.setItem(DEMO_STORAGE_KEY, 'true');
    } else {
      window.sessionStorage.removeItem(DEMO_STORAGE_KEY);
    }
  } catch {
    // Ignore storage errors in restricted environments
  }
}

interface AuthState {
  isAuthenticated: boolean;
  isRestoring: boolean;
  isDemoMode: boolean;
  token: string | null;
  user: User | null;
  activeOrg: Organization | null;
  organizations: Organization[];
  login: (email: string, password: string) => Promise<void>;
  enterDemoMode: () => void;
  restoreSession: () => Promise<void>;
  logout: () => void;
  setActiveOrg: (org: Organization) => void;
}

const initialDemoActive = readDemoStorageFlag();
if (initialDemoActive) {
  setDemoMode(true);
  setApiAuth(null, DEMO_ORG.id);
}

export const useAuthStore = create<AuthState>((set, get) => ({
  isAuthenticated: initialDemoActive,
  isRestoring: false,
  isDemoMode: initialDemoActive,
  token: null,
  user: initialDemoActive ? { ...DEMO_USER } : null,
  activeOrg: initialDemoActive ? { ...DEMO_ORG } : null,
  organizations: initialDemoActive ? [{ ...DEMO_ORG }] : [],

  login: async (email: string, password: string) => {
    writeDemoStorageFlag(false);
    setDemoMode(false);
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
      isDemoMode: false,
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

  enterDemoMode: () => {
    writeDemoStorageFlag(true);
    setDemoMode(true);
    setApiAuth(null, DEMO_ORG.id);
    set({
      isAuthenticated: true,
      isRestoring: false,
      isDemoMode: true,
      token: null,
      user: { ...DEMO_USER },
      activeOrg: { ...DEMO_ORG },
      organizations: [{ ...DEMO_ORG }],
    });
  },

  restoreSession: async () => {
    if (get().isDemoMode || readDemoStorageFlag()) {
      setDemoMode(true);
      setApiAuth(null, DEMO_ORG.id);
      set({
        isAuthenticated: true,
        isRestoring: false,
        isDemoMode: true,
        token: null,
        user: get().user || { ...DEMO_USER },
        activeOrg: get().activeOrg || { ...DEMO_ORG },
        organizations: get().organizations.length > 0 ? get().organizations : [{ ...DEMO_ORG }],
      });
      return;
    }

    if (isStaticPagesHost()) {
      setDemoMode(false);
      setApiAuth(null, null);
      set({
        isAuthenticated: false,
        isRestoring: false,
        isDemoMode: false,
        token: null,
        user: null,
        activeOrg: null,
        organizations: [],
      });
      return;
    }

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
      setDemoMode(false);
      setApiAuth(null, orgData.id);
      set({
        isAuthenticated: true,
        isRestoring: false,
        isDemoMode: false,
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
      if (get().isDemoMode) {
        set({ isRestoring: false });
        return;
      }
      setDemoMode(false);
      setApiAuth(null, null);
      set({
        isAuthenticated: false,
        isRestoring: false,
        isDemoMode: false,
        token: null,
        user: null,
        activeOrg: null,
        organizations: [],
      });
    }
  },

  logout: () => {
    const wasDemoMode = get().isDemoMode;
    writeDemoStorageFlag(false);
    setDemoMode(false);
    if (!wasDemoMode && !isStaticPagesHost()) {
      void api.auth.logout().catch(() => {});
    }
    setApiAuth(null, null);
    set({
      isAuthenticated: false,
      isRestoring: false,
      isDemoMode: false,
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

// Keep client.ts demoModeActive synchronized on any direct Zustand state updates (e.g. in tests)
useAuthStore.subscribe((state) => {
  setDemoMode(state.isDemoMode);
});

// Listen for global auth expired events
if (typeof window !== 'undefined') {
  let isExpiredHandling = false;
  window.addEventListener('veltrix:auth_expired', () => {
    if (useAuthStore.getState().isDemoMode) return;
    if (isExpiredHandling) return;
    isExpiredHandling = true;
    setApiAuth(null, null);
    useAuthStore.setState({
      isAuthenticated: false,
      isRestoring: false,
      isDemoMode: false,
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
