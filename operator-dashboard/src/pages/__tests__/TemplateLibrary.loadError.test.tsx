/** Bug #341: a failed templates load shows an error with Retry, never "0 templates / no match". */
import { screen, fireEvent } from '@testing-library/react';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import { serverError, rateLimited } from '@/__tests__/setup/httpErrors';
import TemplateLibrary from '../TemplateLibrary';
import apiClient from '@/api/client';
import { clientsApi } from '@/api';

jest.mock('@/api/client');
jest.mock('@/api');

const tpl = { id: 1, name: 'Personal Story', description: 'd', bestFor: 'b', difficulty: 'medium', required: [], recommended: [], optional: [], requiresWebSearch: false };

describe('TemplateLibrary load failure (#341)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    jest.mocked(clientsApi.list).mockResolvedValue([]);
  });

  it('500: error + Retry, no "No templates match" copy; Retry reloads', async () => {
    let calls = 0;
    jest.mocked(apiClient.get).mockImplementation((url: string) => {
      if (url === '/api/generator/templates') {
        calls += 1;
        return calls === 1 ? Promise.reject(serverError()) : Promise.resolve({ data: [tpl] });
      }
      return Promise.resolve({ data: [] });
    });
    renderWithProviders(<TemplateLibrary />);
    expect(await screen.findByText(/couldn't load the template library/i)).toBeInTheDocument();
    expect(screen.queryByText(/No templates match your filters/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/0 content templates/i)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /retry/i }));
    expect(await screen.findByText(/1 content templates/i)).toBeInTheDocument();
  });

  it('429 with Retry-After: 30 says when to retry', async () => {
    jest.mocked(apiClient.get).mockRejectedValue(rateLimited(30));
    renderWithProviders(<TemplateLibrary />);
    expect(await screen.findByText(/try again in 30 seconds/i)).toBeInTheDocument();
  });
});
