import { describe, it, expect, jest } from '@jest/globals';
import { render, screen } from '@testing-library/react';
import { MemoryRouter, useLocation, useRoutes } from 'react-router-dom';
import ProtectedRoute from '@/components/layout/ProtectedRoute';
import { legacyAliasRoutes } from '../legacyAliases';

jest.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({ isAuthenticated: false, isLoading: false, user: null }),
}));

function LoginProbe() {
  const loc = useLocation();
  return <div data-testid="login">{loc.pathname + loc.search}</div>;
}

function Routes() {
  return useRoutes([
    { path: '/login', element: <LoginProbe /> },
    ...legacyAliasRoutes,
    {
      path: '/dashboard/*',
      element: (
        <ProtectedRoute>
          <div>secret</div>
        </ProtectedRoute>
      ),
    },
    { path: '*', element: <div data-testid="404">not found</div> },
  ]);
}

describe('legacy route aliases (issue-039)', () => {
  it.each([
    ['/settings', '/login?next=%2Fdashboard%2Fsettings'],
    ['/clients', '/login?next=%2Fdashboard%2Fclients'],
    ['/settings?tab=credits', '/login?next=%2Fdashboard%2Fsettings%3Ftab%3Dcredits'],
  ])('signed-out %s goes to the login guard, not a 404', (from, expected) => {
    render(
      <MemoryRouter initialEntries={[from]}>
        <Routes />
      </MemoryRouter>
    );
    expect(screen.queryByTestId('404')).toBeNull();
    expect(screen.getByTestId('login').textContent).toBe(expected);
  });
});
