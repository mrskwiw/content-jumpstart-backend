import { describe, it, expect, beforeEach, jest } from '@jest/globals';
import { screen, act } from '@testing-library/react';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import AppLayout from '../AppLayout';
import { usePersistedSettings } from '@/hooks/usePersistedSettings';

jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock('@/api/credits', () => ({ creditsApi: { getBalance: jest.fn(() => Promise.resolve({ balance: 5 })) } }));
jest.mock('@/api/teams', () => ({
  TEAM_KEYS: { myInvites: ['team', 'invites', 'mine'] },
  teamsApi: { listMyInvites: jest.fn(() => Promise.resolve({ invites: [] })) },
}));
jest.mock('@/components/ui/AIAssistantSidebar', () => ({ __esModule: true, default: () => null }));

function Saver() {
  const s = usePersistedSettings('preferences', { timezone: '', compactView: false, autoRefresh: true });
  return (
    <>
      <button onClick={() => s.setValue('compactView', true)}>set</button>
      <button onClick={s.save}>save</button>
    </>
  );
}

describe('AppLayout compact density (#299)', () => {
  beforeEach(() => localStorage.clear());

  it('adds the compact class from saved prefs', () => {
    localStorage.setItem('cj:settings:preferences', JSON.stringify({ timezone: '', compactView: true, autoRefresh: true }));
    renderWithProviders(<AppLayout />);
    expect(screen.getByTestId('app-layout-root')).toHaveClass('compact');
  });

  it('is not compact by default and reacts live when preferences are saved', () => {
    renderWithProviders(<><AppLayout /><Saver /></>);
    expect(screen.getByTestId('app-layout-root')).not.toHaveClass('compact');
    act(() => { screen.getByText('set').click(); });
    act(() => { screen.getByText('save').click(); });
    expect(screen.getByTestId('app-layout-root')).toHaveClass('compact');
  });
});
