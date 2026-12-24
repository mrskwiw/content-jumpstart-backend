/**
 * Bug #300: GET /api/research/analytics returns snake_case, but the Research
 * Analytics page reads camelCase, so every KPI rendered as zero. The API client
 * must map the wire payload into the typed `ResearchAnalytics` shape.
 */
import { describe, it, expect, beforeEach } from '@jest/globals';
import type { AxiosResponse } from 'axios';
import { researchApi } from '../research';
import apiClient from '../client';

jest.mock('../client');

const mockGet = apiClient.get as jest.MockedFunction<typeof apiClient.get>;

describe('researchApi.getAnalytics (snake_case wire format)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it('maps a snake_case payload to the camelCase ResearchAnalytics shape', async () => {
    mockGet.mockResolvedValueOnce({
      data: {
        total_revenue: 120.5,
        total_api_cost: 8.34,
        profit_margin: 93.1,
        total_executions: 35,
        cache_hit_rate: 20,
        cache_savings: 24.1,
        avg_cost_per_tool: 0.2383,
        date_range: 365,
        top_tools: [
          {
            tool_name: 'competitive_analysis',
            execution_count: 12,
            total_revenue: 60,
            total_api_cost: 3.5,
          },
        ],
      },
    } as unknown as AxiosResponse);

    const result = await researchApi.getAnalytics(365);

    expect(mockGet).toHaveBeenCalledWith('/api/research/analytics', { params: { days: 365 } });
    expect(result.totalExecutions).toBe(35);
    expect(result.totalApiCost).toBe(8.34);
    expect(result.totalRevenue).toBe(120.5);
    expect(result.profitMargin).toBe(93.1);
    expect(result.cacheHitRate).toBe(20);
    expect(result.cacheSavings).toBe(24.1);
    expect(result.avgCostPerTool).toBe(0.2383);
    expect(result.dateRange).toBe(365);
    expect(result.topTools).toEqual([
      {
        toolName: 'competitive_analysis',
        toolLabel: 'Competitive Analysis',
        executionCount: 12,
        totalRevenue: 60,
        totalApiCost: 3.5,
      },
    ]);
  });

  it('defaults missing fields to zero / empty list', async () => {
    mockGet.mockResolvedValueOnce({ data: {} } as unknown as AxiosResponse);
    const result = await researchApi.getAnalytics();
    expect(mockGet).toHaveBeenCalledWith('/api/research/analytics', { params: { days: 90 } });
    expect(result.totalExecutions).toBe(0);
    expect(result.topTools).toEqual([]);
    expect(result.dateRange).toBe(90);
    // A missing total is "unknown", never a fabricated 0 (issue-045).
    expect(result.totalCreditsSpent).toBeNull();
  });

  it('passes a real zero total through as 0', async () => {
    mockGet.mockResolvedValueOnce({
      data: { total_credits_spent: 0 },
    } as unknown as AxiosResponse);
    expect((await researchApi.getAnalytics()).totalCreditsSpent).toBe(0);
  });
});
