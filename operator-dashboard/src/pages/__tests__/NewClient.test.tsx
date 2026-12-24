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

const mockNavigate = jest.fn();
jest.mock('react-router-dom', () => ({
  ...jest.requireActual<typeof import('react-router-dom')>('react-router-dom'),
  useNavigate: () => mockNavigate,
}));

describe('NewClient Cancel (issue-060)', () => {
  beforeEach(() => mockNavigate.mockClear());

  it('leaves immediately when the form is untouched', () => {
    const confirmSpy = jest.spyOn(window, 'confirm');
    render(<NewClient />);
    fireEvent.click(screen.getByRole('button', { name: /^cancel$/i }));
    expect(confirmSpy).not.toHaveBeenCalled();
    expect(mockNavigate).toHaveBeenCalledWith('/dashboard/clients');
    confirmSpy.mockRestore();
  });

  it('asks first when the form is dirty, and stays if declined', async () => {
    const confirmSpy = jest.spyOn(window, 'confirm').mockReturnValue(false);
    render(<NewClient />);
    fireEvent.change(document.getElementById('profile-companyName') as HTMLElement, { target: { value: 'Acme' } });
    await screen.findByDisplayValue('Acme');
    fireEvent.click(screen.getByRole('button', { name: /^cancel$/i }));
    expect(confirmSpy).toHaveBeenCalledTimes(1);
    expect(mockNavigate).not.toHaveBeenCalled();
    confirmSpy.mockReturnValue(true);
    fireEvent.click(screen.getByRole('button', { name: /^cancel$/i }));
    expect(mockNavigate).toHaveBeenCalledWith('/dashboard/clients');
    confirmSpy.mockRestore();
  });
});
