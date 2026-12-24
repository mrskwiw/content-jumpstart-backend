import { describe, it, expect } from '@jest/globals';
import { getFieldErrors, formatApiError } from '../errors';

const err = (status: number, data: unknown) => ({ response: { status, data } });

describe('getFieldErrors', () => {
  it('maps a FastAPI 422 detail to camelCase field messages', () => {
    const e = err(422, {
      detail: [
        { loc: ['body', 'email'], msg: 'value is not a valid email address' },
        { loc: ['body', 'business_description'], msg: 'Value error, too short' },
        { loc: ['body', 'email'], msg: 'second message ignored' },
      ],
    });
    expect(getFieldErrors(e)).toEqual({
      email: 'value is not a valid email address',
      businessDescription: 'too short',
    });
  });

  it('is empty for non-422 errors and malformed bodies', () => {
    expect(getFieldErrors(err(500, { detail: [{ loc: ['body', 'x'], msg: 'm' }] }))).toEqual({});
    expect(getFieldErrors(err(422, { detail: 'nope' }))).toEqual({});
    expect(getFieldErrors(new Error('x'))).toEqual({});
    expect(getFieldErrors(null)).toEqual({});
  });
});

describe('formatApiError', () => {
  it('returns a string detail unchanged', () => {
    expect(formatApiError('Nope')).toBe('Nope');
  });

  it('joins the msg of each entry in a FastAPI 422 array', () => {
    const detail = [
      { type: 'string_too_long', loc: ['body', 'password'], msg: 'String should have at most 128 characters' },
      { type: 'value_error', loc: ['body', 'email'], msg: 'Value error, bad email' },
    ];
    expect(formatApiError(detail)).toBe('String should have at most 128 characters; bad email');
  });

  it('uses msg or message from an object detail', () => {
    expect(formatApiError({ msg: 'Bad thing' })).toBe('Bad thing');
    expect(formatApiError({ message: 'Other thing' })).toBe('Other thing');
  });

  it('never returns an object: unknown shapes and null fall back to a generic message', () => {
    expect(typeof formatApiError({ foo: 1 })).toBe('string');
    expect(formatApiError({ foo: 1 })).toMatch(/invalid/i);
    expect(formatApiError(null)).toMatch(/invalid/i);
    expect(formatApiError(undefined)).toMatch(/invalid/i);
    expect(formatApiError([])).toMatch(/invalid/i);
  });
});
