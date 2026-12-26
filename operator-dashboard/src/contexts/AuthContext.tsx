/* eslint-disable react-refresh/only-export-components -- intentional mixed export: context Provider component + `useAuth` hook share this module by design (HMR/DX rule, not correctness). */
import { AxiosError } from 'axios';
import { createContext, useContext, useState, useEffect, useRef, type ReactNode } from 'react';
import type { User, LoginRequest } from '@/types/api';
import { authApi, clearLogoutPending, isLogoutPending } from '@/api/auth';
import { queryClient } from '@/providers/queryClient';
import { readCsrfToken } from '@/api/csrf';
import { endSession, isCsrfFailure } from '@/api/client';
import { upgradeLegacySession } from '@/api/sessionUpgrade';

interface AuthContextType {
  user: User | null;
  isAuthenticated: boolean;
  isLoading: boolean;
  login: (credentials: LoginRequest) => Promise<void>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextType | undefined>(undefined);

// Proactively refresh the access token on user activity so it never expires
// during an active session. Fires at most once every 30 minutes.
const ACTIVITY_REFRESH_INTERVAL_MS = 30 * 60 * 1000;

/**
 * The cached first-paint user, if a well-formed one is stored.
 *
 * @returns the cached user, or `null` when absent or unreadable
 */
function readCachedUser(): User | null {
  const stored = localStorage.getItem('user');
  if (stored === null) return null;
  try {
    const parsed: unknown = JSON.parse(stored);
    if (typeof parsed === 'object' && parsed !== null && typeof (parsed as { id?: unknown }).id === 'string') {
      return parsed as User;
    }
  } catch (error: unknown) {
    console.error('Failed to read the cached user:', error);
  }
  return null;
}

/**
 * Whether a `/me` rejection is transient (no response, 429 or 5xx), so it says
 * nothing about whether the session is valid.
 *
 * @param error - the rejection from `authApi.me()`
 * @returns true for a network error, HTTP 429 or any 5xx
 */
function isTransientFailure(error: unknown): boolean {
  if (!(error instanceof AxiosError)) return false;
  const status = error.response?.status;
  return status === undefined || status === 429 || status >= 500;
}

/**
 * Whether a rejection is the plain "not signed in" answer from `/me`.
 *
 * @param error - the rejection from `authApi.me()`
 * @returns true for an HTTP 401
 */
function isUnauthorized(error: unknown): boolean {
  return error instanceof AxiosError && error.response?.status === 401;
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const lastRefreshRef = useRef<number>(Date.now());
  const isAuthenticatedRef = useRef<boolean>(false);
  // Session generation: login() and logout() advance it, and the boot probe drops
  // its answer when it moved on, so a /me that started before a login or logout
  // can never undo it (a late 401 signing out, or a late 200 signing back in).
  const sessionGenerationRef = useRef<number>(0);

  useEffect(() => {
    isAuthenticatedRef.current = user !== null;
  }, [user]);

  // Boot (spec §8.2, §8.4): upgrade a legacy stored session, then ask /me whether
  // the cookies hold a session. The cached user only paints early when the readable
  // cj_csrf cookie says a session probably exists; /me always has the last word.
  useEffect(() => {
    let cancelled = false;

    const boot = async (): Promise<void> => {
      const generation = sessionGenerationRef.current;
      /** True once the boot answer no longer applies (unmounted, or a login/logout ran). */
      const isStale = (): boolean => cancelled || sessionGenerationRef.current !== generation;

      // A logout the server never confirmed (bug #347): send it again before trusting
      // the cookies. Never ask /me and never paint the cached user; end signed out.
      // The flag clears only on a 2xx, so a failure here is retried on the next load.
      if (isLogoutPending()) {
        await authApi.logout();
        if (cancelled) return;
        localStorage.removeItem('user');
        setUser(null);
        setIsLoading(false);
        return;
      }

      const cached = readCachedUser();
      const cachedShown = cached !== null && readCsrfToken() !== null;
      if (cachedShown) {
        setUser(cached);
        setIsLoading(false);
      }

      await upgradeLegacySession();

      try {
        const me = await authApi.me();
        if (isStale()) return;
        if (cached !== null && cached.id !== me.id) {
          // Another user's session replaced the cached one: drop their cached data.
          queryClient.clear();
        }
        localStorage.setItem('user', JSON.stringify(me));
        setUser(me);
      } catch (error: unknown) {
        if (isStale()) return;
        if (!isUnauthorized(error)) {
          console.error('Failed to load the session:', error);
          // A network error, 429 or 5xx is not "signed out": keep the cached user
          // that is already shown; the next request's 401 handling decides for real.
          // Any other answer (e.g. a 403 for an unverified account) signs out.
          if (cachedShown && isTransientFailure(error)) return;
        }
        localStorage.removeItem('user');
        setUser(null);
      } finally {
        if (!cancelled) setIsLoading(false);
      }
    };

    void boot();
    return () => {
      cancelled = true;
    };
  }, []);

  // Silently refresh the cookie session on user activity (click or keydown).
  // Debounced to ACTIVITY_REFRESH_INTERVAL_MS so it fires at most once per interval.
  // Keeps the session alive for active users without any perceptible delay.
  useEffect(() => {
    const handleActivity = async () => {
      const now = Date.now();
      if (now - lastRefreshRef.current < ACTIVITY_REFRESH_INTERVAL_MS) return;
      if (!isAuthenticatedRef.current) return;

      lastRefreshRef.current = now;
      try {
        await authApi.refresh();
      } catch (error: unknown) {
        if (isCsrfFailure(error)) {
          // Stale cookies without a matching CSRF token (ruling R8): end the session
          // through the client's shared once-only path (logout, clear, /login).
          setUser(null);
          await endSession();
        }
        // Any other failure is silent — the 401 interceptor in client.ts handles it
        // on the next actual API call and redirects to login if needed.
      }
    };

    window.addEventListener('click', handleActivity);
    window.addEventListener('keydown', handleActivity);
    return () => {
      window.removeEventListener('click', handleActivity);
      window.removeEventListener('keydown', handleActivity);
    };
  }, []);

  const login = async (credentials: LoginRequest) => {
    try {
      const response = await authApi.login(credentials);

      if (response?.mfa_setup_required) {
        throw new Error(
          'MFA enrollment is required for your account. Contact your administrator to complete setup.'
        );
      }

      if (!response?.user) {
        throw new Error('Login failed: response missing user data.');
      }

      // A completed login wins over a boot probe still in flight.
      sessionGenerationRef.current += 1;
      // Its new cookies replaced the old session's, so no logout is owed any more.
      clearLogoutPending();
      // The tokens are httpOnly cookies now; only the user is stored.
      localStorage.setItem('user', JSON.stringify(response.user));

      // Drop any cached query data from a prior session before the new user's
      // components mount, so no other operator's clients/projects/balance can be
      // read from the session-lived singleton QueryClient (cross-user cache boundary).
      queryClient.clear();
      setUser(response.user);
      setIsLoading(false);
    } catch (error) {
      console.error('Login failed:', error);
      throw error;
    }
  };

  const logout = async () => {
    // Signing out wins over a boot probe still in flight (a late /me must not
    // repopulate the user).
    sessionGenerationRef.current += 1;
    try {
      await authApi.logout();
    } finally {
      setUser(null);
      setIsLoading(false);
      // Clear all cached per-user query data so the next operator to log in on this
      // same tab cannot read the previous user's clients/projects/balance/etc. from
      // the session-lived singleton QueryClient.
      queryClient.clear();
    }
  };

  const value = {
    user,
    isAuthenticated: !!user,
    isLoading,
    login,
    logout,
  };

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const context = useContext(AuthContext);
  if (context === undefined) {
    throw new Error('useAuth must be used within an AuthProvider');
  }
  return context;
}
