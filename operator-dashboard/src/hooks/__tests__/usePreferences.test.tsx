import { describe, it, expect, beforeEach, jest } from '@jest/globals';
import { act, render, renderHook, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import { useAutoRefreshInterval } from '../usePreferences';

jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

const DEFAULTS = { timezone: '', compactView: false, autoRefresh: true };

function setAutoRefresh(value: boolean) {
  localStorage.setItem('cj:settings:preferences', JSON.stringify({ ...DEFAULTS, autoRefresh: value }));
  act(() => { window.dispatchEvent(new CustomEvent('cj:settings-changed', { detail: 'preferences' })); });
}

describe('useAutoRefreshInterval (#299)', () => {
  beforeEach(() => localStorage.clear());

  it('is the interval while on, false when off, and recovers when re-enabled (mounted)', () => {
    const { result } = renderHook(() => useAutoRefreshInterval(30000));
    expect(result.current).toBe(30000);
    setAutoRefresh(false);
    expect(result.current).toBe(false);
    setAutoRefresh(true);
    expect(result.current).toBe(30000);
  });

  it('a mounted query polls only while auto-refresh is on, and resumes after re-enable', () => {
    jest.useFakeTimers();
    try {
      const queryFn = jest.fn(() => Promise.resolve('ok'));
      function Poller() {
        const ms = useAutoRefreshInterval(1000);
        useQuery({ queryKey: ['poll'], queryFn, refetchInterval: ms, staleTime: 0 });
        return <span>poller</span>;
      }
      const client = new QueryClient();
      render(<QueryClientProvider client={client}><Poller /></QueryClientProvider>);
      expect(screen.getByText('poller')).toBeTruthy();
      const settle = async (ms: number) => { await act(async () => { await jest.advanceTimersByTimeAsync(ms); }); };
      return (async () => {
        await settle(0);
        const initial = queryFn.mock.calls.length;
        await settle(3100);
        const whileOn = queryFn.mock.calls.length;
        expect(whileOn).toBeGreaterThan(initial);
        setAutoRefresh(false);
        await settle(5000);
        const afterOff = queryFn.mock.calls.length;
        await settle(5000);
        expect(queryFn.mock.calls.length).toBe(afterOff);
        setAutoRefresh(true);
        await settle(3100);
        expect(queryFn.mock.calls.length).toBeGreaterThan(afterOff);
      })().finally(() => { jest.useRealTimers(); });
    } catch (e) { jest.useRealTimers(); throw e; }
  });
});
