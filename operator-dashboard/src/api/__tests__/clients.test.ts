/**
 * Tests for clients API module
 */
import { describe, it, expect, beforeEach, jest } from '@jest/globals';
import type { AxiosResponse } from 'axios';
import { clientsApi } from '../clients';
import apiClient from '../client';
import type { Client } from '@/types/domain';

// Mock the API client
jest.mock('../client');

const mockedApiClient = apiClient as jest.Mocked<typeof apiClient>;

describe('Clients API', () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  describe('list', () => {
    it('should fetch all clients', async () => {
      const mockClients: Client[] = [
        {
          id: 'client-1',
          name: 'Test Client',
          businessDescription: 'Test description',
          createdAt: '2026-01-01T00:00:00Z',
        },
      ];

      mockedApiClient.get.mockResolvedValue({ data: mockClients } as AxiosResponse);

      const result = await clientsApi.list();

      expect(apiClient.get).toHaveBeenCalledWith('/api/clients/', { params: { archived: false } });
      expect(result).toEqual(mockClients);
    });
  });

  describe('get', () => {
    it('should fetch a single client by ID', async () => {
      const mockClient: Client = {
        id: 'client-1',
        name: 'Test Client',
        businessDescription: 'Test description',
        createdAt: '2026-01-01T00:00:00Z',
      };

      mockedApiClient.get.mockResolvedValue({ data: mockClient } as AxiosResponse);

      const result = await clientsApi.get('client-1');

      expect(apiClient.get).toHaveBeenCalledWith('/api/clients/client-1');
      expect(result).toEqual(mockClient);
    });
  });

  describe('create', () => {
    it('should create a client with only required fields', async () => {
      const input = {
        name: 'New Client',
      };

      const mockResponse: Client = {
        id: 'client-new',
        name: 'New Client',
        createdAt: '2026-01-01T00:00:00Z',
      };

      mockedApiClient.post.mockResolvedValue({ data: mockResponse } as AxiosResponse);

      const result = await clientsApi.create(input);

      expect(apiClient.post).toHaveBeenCalledWith('/api/clients/', {
        name: 'New Client',
      });

      expect(result).toEqual(mockResponse);
    });

    it('should convert camelCase to snake_case for backend', async () => {
      const input = {
        name: 'Test Client',
        businessDescription: 'Test business',
        idealCustomer: 'B2B',
        mainProblemSolved: 'Problem',
        tonePreference: 'professional',
        customerPainPoints: ['Pain 1'],
        customerQuestions: ['Question 1'],
      };

      mockedApiClient.post.mockResolvedValue({
        data: { id: 'client-x', name: 'Test Client', createdAt: '2026-01-01T00:00:00Z' },
      } as AxiosResponse);

      await clientsApi.create(input);

      expect(apiClient.post).toHaveBeenCalledWith('/api/clients/', {
        name: 'Test Client',
        business_description: 'Test business',
        ideal_customer: 'B2B',
        main_problem_solved: 'Problem',
        tone_preference: 'professional',
        customer_pain_points: ['Pain 1'],
        customer_questions: ['Question 1'],
      });
    });
  });

  describe('update', () => {
    it('should update client with camelCase to snake_case conversion', async () => {
      const input = {
        name: 'Updated',
        businessDescription: 'Updated desc',
      };

      mockedApiClient.patch.mockResolvedValue({
        data: { id: 'client-1', name: 'Updated', createdAt: '2026-01-01T00:00:00Z' },
      } as AxiosResponse);

      await clientsApi.update('client-1', input);

      expect(apiClient.patch).toHaveBeenCalledWith('/api/clients/client-1', {
        name: 'Updated',
        business_description: 'Updated desc',
      });
    });
  });

  describe('exportProfile', () => {
    it('should export client profile and extract filename', async () => {
      const mockBlob = new Blob(['content']);
      mockedApiClient.get.mockResolvedValue({
        data: mockBlob,
        headers: { 'content-disposition': 'attachment; filename="profile.md"' },
      } as AxiosResponse);

      const result = await clientsApi.exportProfile('client-1');

      expect(result.blob).toBe(mockBlob);
      expect(result.filename).toBe('profile.md');
    });
  });
  // BUGS #359: the client's confirmed Google listing.
  describe('Google listing', () => {
    const saved = {
      id: 'c1',
      name: 'Acme',
      createdAt: '2026-01-01T00:00:00Z',
      googleListing: {
        status: 'confirmed',
        placeId: 'ChIJ-x',
        name: 'Acme',
        address: '1 Main St',
        confirmedAt: '2026-12-28T15:00:00+00:00',
      },
    };

    it('finds candidates, sending only the non-blank search fields', async () => {
      const found = {
        queryName: 'Acme',
        queryLocation: 'Austin, TX',
        candidates: [{ placeId: 'ChIJ-x', name: 'Acme', suggested: true }],
      };
      mockedApiClient.get.mockResolvedValue({ data: found } as AxiosResponse);
      const result = await clientsApi.findGoogleListingCandidates('c1', {
        name: 'Acme',
        location: '  ',
        website: undefined,
      });
      expect(apiClient.get).toHaveBeenCalledWith('/api/clients/c1/google-listing/candidates', {
        params: { name: 'Acme' },
      });
      expect(result).toEqual(found);
    });

    it('rejects a candidate list in the wrong shape', async () => {
      mockedApiClient.get.mockResolvedValue({ data: { candidates: 'nope' } } as AxiosResponse);
      await expect(clientsApi.findGoogleListingCandidates('c1')).rejects.toThrow();
      expect(apiClient.get).toHaveBeenCalledWith('/api/clients/c1/google-listing/candidates', {
        params: {},
      });
    });

    it('saves a listing and returns the client', async () => {
      mockedApiClient.put.mockResolvedValue({ data: saved } as AxiosResponse);
      const body = {
        forName: 'Acme',
        forLocation: 'Austin, TX',
        status: 'confirmed' as const,
        placeId: 'ChIJ-x',
        name: 'Acme',
        address: '1 Main St',
      };
      const result = await clientsApi.setGoogleListing('c1', body);
      expect(apiClient.put).toHaveBeenCalledWith('/api/clients/c1/google-listing', body);
      expect(result.googleListing?.placeId).toBe('ChIJ-x');
    });

    it('clears the listing', async () => {
      mockedApiClient.delete.mockResolvedValue({
        data: { ...saved, googleListing: null },
      } as AxiosResponse);
      const result = await clientsApi.clearGoogleListing('c1');
      expect(apiClient.delete).toHaveBeenCalledWith('/api/clients/c1/google-listing');
      expect(result.googleListing).toBeNull();
    });
  });
});
