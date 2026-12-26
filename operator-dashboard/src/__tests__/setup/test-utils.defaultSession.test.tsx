/**
 * The shared test wrapper never touches the network for the session probe:
 * `authApi.me` defaults to a 401, so providers render signed out.
 */
import { describe, it, expect, jest } from '@jest/globals';
import { screen, waitFor } from '@testing-library/react';
import { authApi } from '@/api/auth';
import { useAuth } from '@/contexts/AuthContext';
import { renderWithProviders } from './test-utils';

function Probe() {
  const { isLoading, isAuthenticated } = useAuth();
  return <div>{isLoading ? 'loading' : isAuthenticated ? 'signed-in' : 'signed-out'}</div>;
}

describe('shared test providers', () => {
  it('make no real request and end signed out', async () => {
    const open = jest.spyOn(XMLHttpRequest.prototype, 'open');
    const consoleError = jest.spyOn(console, 'error');

    renderWithProviders(<Probe />);

    await waitFor(() => expect(screen.getByText('signed-out')).toBeInTheDocument());
    expect(authApi.me).toHaveBeenCalledTimes(1);
    expect(open).not.toHaveBeenCalled();
    expect(consoleError).not.toHaveBeenCalledWith('Failed to load the session:', expect.anything());
  });
});
