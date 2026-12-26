/** AUTH-COOKIES: the session status comes from AuthContext, not localStorage. */
import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { screen, fireEvent, waitFor } from '@testing-library/react';
import { LOGOUT_PENDING_KEY } from '@/api/auth';
import { renderWithRouter } from '@/__tests__/setup/test-utils';
import { SecurityTab } from '../SecurityTab';

let isAuthenticated = true;

jest.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({
    user: { isSuperuser: false },
    isAuthenticated,
    logout: jest.fn<() => Promise<void>>(),
  }),
}));
jest.mock('../MFAPanel', () => ({ MFAPanel: () => null }));

describe('SecurityTab session status on cookie auth', () => {
  beforeEach(() => localStorage.clear());

  it('shows Authenticated from context with an empty localStorage', () => {
    isAuthenticated = true;
    renderWithRouter(<SecurityTab />);
    expect(localStorage.getItem('access_token')).toBeNull();
    expect(localStorage.getItem('refresh_token')).toBeNull();
    expect(screen.getByText('Authenticated')).toBeInTheDocument();
  });

  it('shows Not authenticated when the context says signed out', () => {
    isAuthenticated = false;
    renderWithRouter(<SecurityTab />);
    expect(screen.getByText('Not authenticated')).toBeInTheDocument();
  });

  it('Sign Out keeps an unconfirmed logout owed across its localStorage wipe (bug #347)', async () => {
    isAuthenticated = true;
    localStorage.setItem(LOGOUT_PENDING_KEY, '1');
    localStorage.setItem('some_pref', 'x');
    renderWithRouter(<SecurityTab />);

    fireEvent.click(screen.getByText('Sign Out & Clear Session'));

    await waitFor(() => expect(localStorage.getItem('some_pref')).toBeNull());
    expect(localStorage.getItem(LOGOUT_PENDING_KEY)).toBe('1');
  });

  it('Sign Out leaves no flag behind when none was owed', async () => {
    isAuthenticated = true;
    localStorage.setItem('some_pref', 'x');
    renderWithRouter(<SecurityTab />);

    fireEvent.click(screen.getByText('Sign Out & Clear Session'));

    await waitFor(() => expect(localStorage.getItem('some_pref')).toBeNull());
    expect(localStorage.getItem(LOGOUT_PENDING_KEY)).toBeNull();
  });
});
