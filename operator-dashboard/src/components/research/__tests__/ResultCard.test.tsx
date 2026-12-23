import { describe, it, expect, jest } from '@jest/globals';
import { render, screen } from '@testing-library/react';
import { ResultCard } from '../ResultCard';
import type { ResearchResult } from '@/types/domain';

const base: ResearchResult = {
  id: 'r1',
  userId: 'u',
  clientId: 'c',
  projectId: 'p',
  toolName: 'competitive_analysis',
  toolLabel: 'Competitive_analysis',
  toolPrice: 250,
  actualCostUsd: 1.5,
  params: {},
  outputs: { json: 'x' },
  data: {},
  status: 'succeeded',
  errorMessage: null,
  durationSeconds: 1130.92020600000001,
  createdAt: '2026-12-19T08:00:00Z',
  inputTokens: null,
  outputTokens: null,
  cacheCreationTokens: null,
  cacheReadTokens: null,
};

describe('ResultCard (Bug #307)', () => {
  it('formats the duration and humanises the tool label', () => {
    render(<ResultCard result={base} onView={jest.fn()} />);
    expect(screen.getByRole('heading', { name: 'Competitive Analysis' })).toBeInTheDocument();
    expect(screen.getByText(/18m 51s/)).toBeInTheDocument();
    expect(screen.queryByText(/50\.9/)).not.toBeInTheDocument();
  });
});
