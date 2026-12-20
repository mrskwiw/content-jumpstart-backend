/**
 * A fresh idempotency key: 8-64 chars of [A-Za-z0-9_-], as the server requires.
 *
 * Mint one per user-intended action (one "Confirm", one "Add to queue") and resend it on
 * every retry or double click of that same action, so the server does the work once.
 */
export function newIdempotencyKey(): string {
  const c = globalThis.crypto as Crypto | undefined;
  if (c?.randomUUID) return c.randomUUID();
  return `k${Date.now().toString(36)}${Math.random().toString(36).slice(2, 12)}`;
}
