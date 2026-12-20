/**
 * NewClient page: Bug #303 — client-side validation must be visible on screen, not
 * only in the console, and must not create a client.
 */
import { describe, it, expect, jest } from '@jest/globals';
import { screen, fireEvent } from '@testing-library/react';
import { renderWithProviders as render } from '@/__tests__/setup/test-utils';
import NewClient from '../NewClient';
import { clientsApi } from '@/api';

describe('NewClient (Bug #303)', () => {
  it('shows field errors and a summary when Save Profile is clicked empty, and creates nothing', async () => {
    const createSpy = jest.spyOn(clientsApi, 'create');
    const errorSpy = jest.spyOn(console, 'error').mockImplementation(() => undefined);
    render(<NewClient />);

    fireEvent.click(screen.getByRole('button', { name: /save profile/i }));

    const summary = await screen.findByRole('alert');
    expect(summary).toHaveTextContent('Company name is required');
    expect(summary).toHaveTextContent('Business description is required');
    expect(screen.getAllByText('Company name is required').length).toBeGreaterThan(1); // inline + summary
    expect(document.getElementById('profile-companyName')).toHaveFocus();
    expect(createSpy).not.toHaveBeenCalled();
    createSpy.mockRestore();
    errorSpy.mockRestore();
  });
});
