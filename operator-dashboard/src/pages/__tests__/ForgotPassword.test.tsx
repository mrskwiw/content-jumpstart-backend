/**
 * BUGS #285: Forgot Password had no h1 (its title was an h2), breaking heading order
 * for screen-reader users, the same issue fixed on Login.
 */
import { describe, it, expect } from '@jest/globals';
import { screen } from '@testing-library/react';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import ForgotPassword from '../ForgotPassword';

describe('ForgotPassword', () => {
  it('has a single page-level h1', () => {
    renderWithProviders(<ForgotPassword />);

    const h1s = screen.getAllByRole('heading', { level: 1 });
    expect(h1s).toHaveLength(1);
    expect(h1s[0]).toHaveTextContent('Reset your password');
  });
});
