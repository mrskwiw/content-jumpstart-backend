import { describe, it, expect } from '@jest/globals';
import { safePostLoginPath, loginPathFor } from '../postLoginRedirect';

describe('safePostLoginPath', () => {
  it.each([
    ['/dashboard', '/dashboard'],
    ['/dashboard/clients', '/dashboard/clients'],
    ['/dashboard/clients?tab=a#x', '/dashboard/clients?tab=a#x'],
    ['/dashboard?x=1', '/dashboard?x=1'],
  ])('keeps same-origin dashboard path %s', (input, expected) => {
    expect(safePostLoginPath(input)).toBe(expected);
  });

  it.each([
    ['//evil.example'],
    ['///evil.example'],
    ['https://evil.example'],
    ['https://evil.example/dashboard'],
    ['javascript:alert(1)'],
    ['/\\evil.example'],
    ['/dashboard\\..\\evil'],
    ['/\\/evil.example'],
    ['%2F%2Fevil.example'],
    ['/%2Fevil.example'],
    ['/dashboard/%5Cevil'],
    ['/dashboard%2F..%2F..%2Fevil'],
    ['/dashboard/../login'],
    ['/dashboardevil'],
    ['/dashboard\n//evil'],
    ['/other'],
    ['dashboard/clients'],
    [''],
  ])('falls back to /dashboard for %j', (input) => {
    expect(safePostLoginPath(input)).toBe('/dashboard');
  });

  it('falls back for null/undefined', () => {
    expect(safePostLoginPath(null)).toBe('/dashboard');
    expect(safePostLoginPath(undefined)).toBe('/dashboard');
  });
});

describe('loginPathFor', () => {
  it('encodes the dashboard location into ?next=', () => {
    expect(loginPathFor('/dashboard/clients', '')).toBe('/login?next=%2Fdashboard%2Fclients');
  });

  it('keeps the query string', () => {
    expect(loginPathFor('/dashboard/clients', '?a=1')).toBe(
      '/login?next=%2Fdashboard%2Fclients%3Fa%3D1'
    );
  });

  it('omits next for non-dashboard locations', () => {
    expect(loginPathFor('/settings', '')).toBe('/login');
  });
});
