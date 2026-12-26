/**
 * a11y-003 (TODO.md, 2026-09-19 audit): Reset Password and Verify Email titled the
 * page with an h2, so screen-reader heading navigation found no h1.
 */
import { describe, it, expect, jest } from '@jest/globals';
import { screen } from '@testing-library/react';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import ResetPassword from '../ResetPassword';
import VerifyEmail from '../VerifyEmail';

jest.mock('@/api/auth', () => ({
  authApi: {
    verifyEmail: jest.fn(() => new Promise(() => {})),
    resendVerification: jest.fn(),
    resetPassword: jest.fn(),
  },
  // AuthProvider boot checks for an owed logout (bug #347).
  isLogoutPending: () => false,
}));

describe('auth page headings', () => {
  it.each([
    ['ResetPassword', ResetPassword, 'Choose a new password'],
    ['VerifyEmail', VerifyEmail, 'Verify your email'],
  ])('%s has a single page-level h1', (_name, Page, title) => {
    renderWithProviders(<Page />);
    const h1s = screen.getAllByRole('heading', { level: 1 });
    expect(h1s).toHaveLength(1);
    expect(h1s[0]).toHaveTextContent(title);
  });
});
