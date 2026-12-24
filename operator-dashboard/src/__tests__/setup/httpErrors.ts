/**
 * Axios-shaped HTTP failures for page tests that mock an API module.
 * (MSW is only wired for the integration suite; page tests mock the API module.)
 */

/** A 500 as the axios client rejects it. */
export function serverError(): Error {
  return Object.assign(new Error('Request failed with status code 500'), {
    response: { status: 500, headers: {}, data: { detail: 'Internal Server Error' } },
  });
}

/** A 429 carrying `Retry-After: <seconds>` the way the axios client rejects it. */
export function rateLimited(seconds = 30): Error {
  return Object.assign(new Error('Request failed with status code 429'), {
    response: { status: 429, headers: { 'retry-after': String(seconds) }, data: {} },
  });
}
