/** issue-025: a server 422 on Edit Client shows the field error, and it clears on change. */
import { describe, it, expect, jest } from '@jest/globals';
import { screen, fireEvent } from '@testing-library/react';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import { EditClientDialog } from '../EditClientDialog';
import type { Client } from '@/types/domain';

const client = { id: 'c1', name: 'Acme', createdAt: '2026-01-01T00:00:00Z' } as unknown as Client;
const emailError = {
  response: {
    status: 422,
    data: { detail: [{ loc: ['body', 'email'], msg: 'value is not a valid email address' }] },
  },
};

function renderDialog(error: unknown) {
  return renderWithProviders(
    <EditClientDialog client={client} open onClose={jest.fn()} onSubmit={jest.fn()} error={error} />
  );
}

describe('EditClientDialog server errors', () => {
  it('server 422 shows the field error next to the field', () => {
    renderDialog(emailError);
    const email = screen.getByLabelText('Email');
    expect(email).toHaveAttribute('aria-invalid', 'true');
    expect(screen.getByRole('alert')).toHaveTextContent(/value is not a valid email address/i);
    expect(email.getAttribute('aria-describedby')).toBeTruthy();
  });

  it('clears the field error once the field is edited', () => {
    renderDialog(emailError);
    fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'a@b.co' } });
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.getByLabelText('Email')).not.toHaveAttribute('aria-invalid');
  });

  it('shows a readable message for a non-422 failure, never a raw exception string', () => {
    renderDialog({ response: { status: 500, data: {} }, message: 'Request failed with status code 500' });
    expect(screen.getByRole('alert')).toHaveTextContent(/server error/i);
  });

  it('limits the company name to the 255-character server limit', () => {
    renderDialog(undefined);
    expect(screen.getByLabelText(/company name/i)).toHaveAttribute('maxLength', '255');
  });
});
