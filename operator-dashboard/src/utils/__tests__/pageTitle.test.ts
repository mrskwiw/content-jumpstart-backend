import { describe, it, expect } from '@jest/globals';
import { pageTitle } from '../pageTitle';

describe('pageTitle (a11y-007)', () => {
  it('names public pages', () => {
    expect(pageTitle('/login')).toBe('Sign in · Content Jumpstart');
    expect(pageTitle('/terms')).toBe('Terms of Service · Content Jumpstart');
  });

  it('names nested dashboard pages by their section', () => {
    expect(pageTitle('/dashboard/clients/abc/keywords')).toBe('Clients · Content Jumpstart');
    expect(pageTitle('/dashboard/clients/new')).toBe('New client · Content Jumpstart');
    expect(pageTitle('/dashboard/settings/connections')).toBe('Connections · Content Jumpstart');
    expect(pageTitle('/dashboard/settings/')).toBe('Settings · Content Jumpstart');
  });

  it('does not match a prefix inside another word', () => {
    expect(pageTitle('/dashboard/teams')).toBe('Content Jumpstart');
  });

  it('falls back to the app name', () => {
    expect(pageTitle('/')).toBe('Content Jumpstart');
  });
});
