/**
 * ResultDetailModal component tests.
 *
 * Verifies the modal renders the selected result content, exposes structured
 * data, and can export the current result payload as a JSON download.
 */
import { afterEach, beforeEach, describe, expect, it, jest } from '@jest/globals';
import { fireEvent, render, screen } from '@testing-library/react';
import { ResultDetailModal } from './ResultDetailModal';
import { researchApi } from '@/api/research';
import type { ResearchResult } from '@/types/domain';

// The preview tab lazily fetches human-readable output from the API.
jest.mock('@/api/research', () => ({
  researchApi: {
    getResearchOutputContent: jest.fn(),
  },
}));

const mockResult: ResearchResult = {
  id: 'rr-1',
  userId: 'user-1',
  clientId: 'client-1',
  projectId: 'proj-1',
  toolName: 'voice_analysis',
  toolLabel: 'Voice Analysis',
  toolPrice: 400,
  actualCostUsd: 0.42,
  params: {},
  outputs: {
    report: 'This is the primary output.',
    summary: 'Short summary',
  },
  data: {
    report: 'This is the primary output.',
    summary: 'Short summary',
  },
  status: 'succeeded',
  errorMessage: null,
  durationSeconds: 65,
  createdAt: '2026-04-27T08:00:00Z',
  inputTokens: null,
  outputTokens: null,
  cacheCreationTokens: null,
  cacheReadTokens: null,
};

describe('ResultDetailModal', () => {
  const createObjectURL = jest.fn(() => 'blob:mock');
  const revokeObjectURL = jest.fn();
  const click = jest.fn();

  beforeEach(() => {
    jest.clearAllMocks();
    (researchApi.getResearchOutputContent as jest.Mock).mockResolvedValue({
      content: 'This is the primary output.',
    });
    Object.defineProperty(global.URL, 'createObjectURL', {
      configurable: true,
      value: createObjectURL,
    });
    Object.defineProperty(global.URL, 'revokeObjectURL', {
      configurable: true,
      value: revokeObjectURL,
    });
    jest.spyOn(document, 'createElement').mockImplementation((tagName: string) => {
      if (tagName === 'a') {
        return {
          href: '',
          download: '',
          click,
        } as unknown as HTMLAnchorElement;
      }
      return document.createElementNS('http://www.w3.org/1999/xhtml', tagName) as HTMLElement;
    });
  });

  afterEach(() => {
    jest.restoreAllMocks();
  });

  it('renders the selected result in preview, data, and metadata tabs', async () => {
    render(<ResultDetailModal result={mockResult} onClose={jest.fn()} />);

    expect(screen.getByText('Voice Analysis')).toBeInTheDocument();
    expect(screen.getByText('report')).toBeInTheDocument();
    // Preview content is fetched asynchronously.
    expect(await screen.findByText('This is the primary output.')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /structured data/i }));
    expect(screen.getByText(/"report": "This is the primary output\."/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /execution details/i }));
    expect(screen.getByText('Status')).toBeInTheDocument();
    expect(screen.getByText('succeeded')).toBeInTheDocument();
    expect(screen.getByText('Duration')).toBeInTheDocument();
    expect(screen.getByText('1m 5s')).toBeInTheDocument();
  });

  it('downloads a JSON snapshot of the result payload', () => {
    render(<ResultDetailModal result={mockResult} onClose={jest.fn()} />);

    // issue-046: named for what it does (one JSON file), not "Download All".
    expect(screen.queryByText(/download all/i)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /download json/i }));

    expect(createObjectURL).toHaveBeenCalledTimes(1);
    expect(click).toHaveBeenCalledTimes(1);
    expect(revokeObjectURL).toHaveBeenCalledWith('blob:mock');
  });

  it('falls back to readable structured data, not a raw error, when the report file is missing', async () => {
    (researchApi.getResearchOutputContent as jest.Mock).mockRejectedValue(
      Object.assign(new Error('Request failed with status code 404'), { response: { status: 404 } })
    );
    const result: ResearchResult = {
      ...mockResult,
      outputs: { markdown: 'data/research/x.md' },
      data: { summary: 'Short summary', competitors: ['Acme', 'Beta'], scores: { seo: 7 } },
    };
    render(<ResultDetailModal result={result} onClose={jest.fn()} />);

    expect(await screen.findByText(/formatted report is no longer available/i)).toBeInTheDocument();
    expect(screen.queryByText(/status code 404/i)).not.toBeInTheDocument();
    expect(screen.getByText('Summary')).toBeInTheDocument();
    expect(screen.getByText('Short summary')).toBeInTheDocument();
    expect(screen.getByText('Acme')).toBeInTheDocument();
    expect(screen.queryByText(/"summary":/)).not.toBeInTheDocument();
  });

  it('says the report is gone only for a 404; a network failure says to try again', async () => {
    (researchApi.getResearchOutputContent as jest.Mock).mockRejectedValue(
      new Error('Network Error')
    );
    const result: ResearchResult = { ...mockResult, outputs: { markdown: 'data/research/x.md' } };
    render(<ResultDetailModal result={result} onClose={jest.fn()} />);

    expect(await screen.findByText(/couldn't load the formatted report/i)).toBeInTheDocument();
    expect(screen.getByText(/try again/i)).toBeInTheDocument();
    expect(screen.queryByText(/no longer available/i)).not.toBeInTheDocument();
  });

  it('falls back to the outputs when data is an empty object', async () => {
    (researchApi.getResearchOutputContent as jest.Mock).mockRejectedValue(
      Object.assign(new Error('Request failed with status code 404'), { response: { status: 404 } })
    );
    const result: ResearchResult = {
      ...mockResult,
      outputs: { markdown: 'data/research/x.md', summary: 'From outputs' },
      data: {},
    };
    render(<ResultDetailModal result={result} onClose={jest.fn()} />);

    expect(await screen.findByText('From outputs')).toBeInTheDocument();
    expect(screen.queryByText('No data was returned for this run.')).not.toBeInTheDocument();
  });
});
