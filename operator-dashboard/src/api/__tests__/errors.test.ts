import { describe, it, expect } from '@jest/globals';
import { getFieldErrors } from '../errors';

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
