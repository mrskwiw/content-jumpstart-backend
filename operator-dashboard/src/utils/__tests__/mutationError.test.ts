import { describe, it, expect } from '@jest/globals';
import { failureMessage, failureReason } from '../mutationError';

describe('failureReason / failureMessage (#341)', () => {
  it('keeps the rate-limit wait wording', () => {
    const e = { response: { status: 429, headers: {}, data: { error: { retry_after: 30 } } } };
    expect(failureReason(e)).toBe('Too many requests. Please try again in 30 seconds.');
  });
  it('uses the server detail for a 4xx', () => {
    expect(failureReason({ response: { status: 400, data: { detail: 'Bad thing' } } })).toBe('Bad thing');
  });
  it('hides 5xx and non-HTTP error text', () => {
    expect(failureReason({ response: { status: 500, data: { detail: 'psycopg2 boom' } } })).not.toMatch(/psycopg2/);
    expect(failureReason(new Error('Request failed with status code 500'))).toBe('Please try again.');
  });
  it('says what failed first', () => {
    expect(failureMessage("Couldn't save", new Error('x'))).toBe("Couldn't save. Please try again.");
  });
});
