import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { render, screen, fireEvent } from '@testing-library/react';
import { renderWithProviders } from '@/test-utils';
import Integrations from '../Integrations';

jest.mock('@/api/settings', () => ({
  settingsApi: {
    getWebSearchConfig: jest.fn(),
    getIntegrationStatus: jest.fn(),
    updateWebSearchConfig: jest.fn(),
    testWebSearchConnection: jest.fn(),
    deleteWebSearchKey: jest.fn(),
  },
}));

import { settingsApi } from '@/api/settings';

beforeEach(() => {
  jest.clearAllMocks();
  (settingsApi.getWebSearchConfig as jest.Mock<() => Promise<unknown>>).mockResolvedValue({
    provider: 'stub',
    brave_api_key_configured: false,
    tavily_api_key_configured: false,
    serpapi_api_key_configured: false,
    can_edit: true, // Task 23: an admin
  });
  (settingsApi.getIntegrationStatus as jest.Mock<() => Promise<unknown>>).mockResolvedValue({});
});

describe('Integrations Cancel (issue-048)', () => {
  it('clears every typed API key', async () => {
    const { wrapper } = renderWithProviders();
    render(<Integrations />, { wrapper });
    const fields = [
      await screen.findByLabelText(/brave.*api key/i),
      screen.getByLabelText(/tavily.*api key/i),
      screen.getByLabelText(/serpapi.*api key/i),
    ] as HTMLInputElement[];
    fields.forEach((f) => fireEvent.change(f, { target: { value: 'abc123' } }));
    fields.forEach((f) => expect(f.value).toBe('abc123'));
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    fields.forEach((f) => expect(f.value).toBe(''));
  });
});
