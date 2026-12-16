import { describe, it, expect } from '@jest/globals';
import { pageTitle } from '../pageTitle';

describe('pageTitle (a11y-007)', () => {
  it('names public pages', () => {
    expect(pageTitle('/login')).toBe('Sign in · Content Jumpstart');
    expect(pageTitle('/terms')).toBe('Terms of Service · Content Jumpstart');
  });

  it('names nested dashboard pages by their section', () => {
    expect(pageTitle('/dashboard/clients')).toBe('Clients · Content Jumpstart');
    expect(pageTitle('/dashboard/clients/abc')).toBe('Client · Content Jumpstart');
    expect(pageTitle('/dashboard/clients/abc/keywords')).toBe('Client keywords · Content Jumpstart');
    expect(pageTitle('/dashboard/projects')).toBe('Projects · Content Jumpstart');
    expect(pageTitle('/dashboard/projects/p1')).toBe('Project · Content Jumpstart');
    expect(pageTitle('/dashboard/clients/new')).toBe('New client · Content Jumpstart');
    expect(pageTitle('/dashboard/settings/connections')).toBe('Connections · Content Jumpstart');
    expect(pageTitle('/dashboard/settings/')).toBe('Settings · Content Jumpstart');
  });

  it('does not match a prefix inside another word', () => {
    expect(pageTitle('/dashboard/teams')).toBe('Content Jumpstart');
  });

  it('does not announce a payment outcome the page may contradict', () => {
    expect(pageTitle('/payment-success')).toBe('Payment status · Content Jumpstart');
  });

  it('falls back to the app name', () => {
    expect(pageTitle('/')).toBe('Content Jumpstart');
  });
});
