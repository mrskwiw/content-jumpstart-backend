/**
 * Accessibility tests for the Settings > Integrations tab (Bug #305).
 *
 * The tab sits under the Settings page <h1>, so its headings must not skip a level.
 */
import { describe, it, expect, jest } from '@jest/globals';
import { screen, within } from '@testing-library/react';
import { renderWithProviders as render } from '@/__tests__/setup/test-utils';
import { IntegrationsTab } from '../IntegrationsTab';

jest.mock('@/api/client', () => ({
  __esModule: true,
  default: {
    get: jest.fn().mockResolvedValue({ data: { status: 'unavailable' } }),
  },
}));

jest.mock('@/api/settings', () => ({
  settingsApi: {
    getWebSearchConfig: jest.fn().mockResolvedValue({}),
  },
}));

jest.mock('@/hooks/usePreferences', () => ({
  useAutoRefreshInterval: () => false,
}));

/**
 * Collect the numeric heading levels in document order.
 *
 * @param container - Element to search within
 * @returns Heading levels (1-6) in the order they appear
 */
function headingLevels(container: HTMLElement): number[] {
  return within(container)
    .getAllByRole('heading')
    .map(h => Number(h.tagName.charAt(1)));
}

describe('IntegrationsTab heading order (#305)', () => {
  it('does not skip a heading level beneath the page h1', async () => {
    const { container } = render(
      <div>
        <h1>Settings</h1>
        <IntegrationsTab />
      </div>
    );

    // Integration names render as headings; wait for the list to appear.
    expect(await screen.findByRole('heading', { name: 'Anthropic Claude API' })).toBeInTheDocument();

    const levels = headingLevels(container);
    expect(levels[0]).toBe(1);
    levels.forEach((level, i) => {
      if (i === 0) return;
      expect(level).toBeLessThanOrEqual(levels[i - 1] + 1);
    });
  });

  it('renders integration names as h2 under the page heading', async () => {
    render(
      <div>
        <h1>Settings</h1>
        <IntegrationsTab />
      </div>
    );

    expect(await screen.findByRole('heading', { level: 2, name: 'Anthropic Claude API' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { level: 3, name: 'Anthropic Claude API' })).toBeNull();
  });
});
