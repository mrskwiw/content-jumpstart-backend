/**
 * Research Library: a finished run says so (issue-047), and one tool has one name everywhere.
 */
import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { renderWithProviders } from '@/test-utils';
import ResearchToolsLibrary from '../Library';

jest.mock('@/api', () => ({
  researchApi: {
    listTools: jest.fn(),
    getClientPrerequisites: jest.fn(),
    getClientHistory: jest.fn(),
    getPricingPreview: jest.fn(),
    getResearchProject: jest.fn(),
    getExecutionOrder: jest.fn(),
    run: jest.fn(),
    generateResearchReport: jest.fn(),
  },
  clientsApi: { list: jest.fn() },
}));
jest.mock('@/api/deliverables', () => ({
  deliverablesApi: { list: jest.fn(), download: jest.fn() },
}));
jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn(), info: jest.fn(), warning: jest.fn() } }));

import { researchApi, clientsApi } from '@/api';
import { deliverablesApi } from '@/api/deliverables';
import { toast } from 'sonner';

const api = researchApi as jest.Mocked<typeof researchApi>;

function renderLibrary() {
  const { wrapper } = renderWithProviders();
  return render(<ResearchToolsLibrary />, { wrapper });
}

beforeEach(() => {
  jest.clearAllMocks();
  api.listTools.mockResolvedValue([
    { name: 'seo_keyword_research', label: 'SEO Keyword Research', status: 'available', category: 'seo', credits: 400 },
  ] as never);
  (clientsApi.list as jest.Mock<() => Promise<unknown>>).mockResolvedValue([{ id: 'c1', name: 'Acme Dental' }]);
  (deliverablesApi.list as jest.Mock<() => Promise<unknown>>).mockResolvedValue([]);
  api.getClientPrerequisites.mockResolvedValue({ clientId: 'c1', tools: [], completedTools: [] } as never);
  api.getClientHistory.mockResolvedValue({ results: [] } as never);
  api.getPricingPreview.mockResolvedValue({ finalCost: 400 } as never);
  api.getResearchProject.mockResolvedValue({ projectId: 'p1' } as never);
  api.getExecutionOrder.mockResolvedValue({ executionOrder: ['seo_keyword_research'] } as never);
  api.run.mockResolvedValue({} as never);
  api.generateResearchReport.mockResolvedValue({ deliverableId: 'd1', fileName: 'report.docx' } as never);
  (deliverablesApi.download as jest.Mock<() => Promise<unknown>>).mockResolvedValue({
    blob: new Blob(['x']),
    filename: 'report.docx',
  });
  URL.createObjectURL = jest.fn(() => 'blob:x');
  URL.revokeObjectURL = jest.fn();
});

async function runSeo() {
  fireEvent.change(await screen.findByLabelText(/select client for research report/i), {
    target: { value: 'c1' },
  });
  fireEvent.click(await screen.findByRole('button', { name: /select SEO Keyword Research/i }));
  fireEvent.click(await screen.findByRole('button', { name: /generate report/i }));
}

describe('Research Library success feedback (issue-047)', () => {
  it('does not call a partial batch a success, and refreshes the deliverables list', async () => {
    api.getExecutionOrder.mockResolvedValue({ executionOrder: ['seo_keyword_research', 'icp_workshop'] } as never);
    api.run.mockImplementation(((args: { tool: string }) =>
      args.tool === 'icp_workshop' ? Promise.reject(new Error('nope')) : Promise.resolve({})) as never);
    renderLibrary();
    await runSeo();
    await waitFor(() => expect(toast.warning).toHaveBeenCalled());
    expect(toast.success).not.toHaveBeenCalled();
    expect((toast.warning as jest.Mock).mock.calls[0][0]).toMatch(/1 of 2 research tools finished/i);
    // deliverables are re-fetched so View Deliverables enables after the first report
    // initial load + client selected + the refresh after the run
    await waitFor(() => expect((deliverablesApi.list as jest.Mock).mock.calls.length).toBeGreaterThanOrEqual(3));
  });

  it('shows a success toast naming the tools and the report after a run', async () => {
    renderLibrary();
    await runSeo();
    await waitFor(() => expect(toast.success).toHaveBeenCalled());
    const message = (toast.success as jest.Mock).mock.calls[0][0] as string;
    expect(message).toMatch(/1 of 1 research tool finished/i);
    expect(message).toContain('report.docx');
  });

  it('uses the catalog name, not a second hand-written one, in run status', async () => {
    api.run.mockImplementation(() => new Promise(() => {})); // stay running
    renderLibrary();
    await runSeo();
    await screen.findByText('Tool Execution Status');
    // the tool card and the run-status row both show the catalog label
    expect(await screen.findAllByText('SEO Keyword Research')).toHaveLength(2);
    expect(screen.queryByText('SEO Keywords')).not.toBeInTheDocument();
  });
});

describe('Research Library category chips (issue-046)', () => {
  it('shows readable category names, not raw identifiers', async () => {
    api.listTools.mockResolvedValue([
      { name: 'competitive_analysis', label: 'Competitive Analysis', status: 'available', category: 'competitive_analysis', credits: 400 },
      { name: 'seo_keyword_research', label: 'SEO Keyword Research', status: 'available', category: 'seo', credits: 400 },
    ] as never);
    renderLibrary();
    expect(await screen.findByRole('button', { name: 'Competitive Analysis' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /competitive_analysis/i })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'SEO' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'All' })).toBeInTheDocument();
  });
});
