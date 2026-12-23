/**
 * Smoke tests for PortfolioNotice page
 */
import { describe, it, expect } from '@jest/globals';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import PortfolioNotice from '../PortfolioNotice';
import { FEATURE_REGISTRY } from '@/config/featureRegistry';

describe('PortfolioNotice Page', () => {
  it('should render without crashing', () => {
    const { container } = renderWithProviders(<PortfolioNotice />);
    expect(container).toBeInTheDocument();
  });

  it('should render notice message', () => {
    const { container } = renderWithProviders(<PortfolioNotice />);
    // Should have text content
    expect(container.textContent).toBeTruthy();
  });

  it('should render as a notice/banner component', () => {
    const { container } = renderWithProviders(<PortfolioNotice />);
    // Should have styled container
    const notice = container.firstChild;
    expect(notice).toBeInTheDocument();
  });
});

describe('PortfolioNotice feature status (Bug #307)', () => {
  it('lists shipped features as working, not coming soon', () => {
    const status = (name: string) =>
      FEATURE_REGISTRY.find((f) => f.name === name)?.status;
    for (const name of [
      'Dashboard & Overview',
      'Analytics Dashboard',
      'Content Calendar',
      'Research Tool Library Page',
      'Stripe Payments',
    ]) {
      expect(status(name)).toBe('complete');
    }
    expect(status('Media Generation')).toBe('complete');
    expect(status('Multi-platform Distribution')).toBe('complete');
  });
});
