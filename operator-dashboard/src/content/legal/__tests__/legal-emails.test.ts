/**
 * Every email address on the legal pages must use the real domain.
 * Terms of Service pointed legal notices at `legal@contentt-jumpstart.com`,
 * a domain we don't own, so legal mail was undeliverable (QA runs #4/#6/#8).
 */
import { readdirSync, readFileSync } from 'fs';
import { join } from 'path';

const LEGAL_DIR = join(__dirname, '..');
const EMAIL = /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[a-z]{2,}/g;

describe('legal page contact emails', () => {
  const pages = readdirSync(LEGAL_DIR).filter((f) => f.endsWith('.html'));

  it('finds the legal pages', () => {
    expect(pages).toEqual(expect.arrayContaining(['terms.html', 'privacy.html']));
  });

  it.each(pages)('%s only uses @content-jumpstart.com addresses', (page) => {
    const emails = readFileSync(join(LEGAL_DIR, page), 'utf8').match(EMAIL) ?? [];
    const foreign = emails.filter((e) => !e.endsWith('@content-jumpstart.com'));
    expect(foreign).toEqual([]);
  });
});

describe('legal page copy defects found by QA (runs #6/#8)', () => {
  const pages = readdirSync(LEGAL_DIR).filter((f) => f.endsWith('.html'));

  it.each(pages)('%s has no empty-parenthesis phone numbers like "()6365152359"', (page) => {
    expect(readFileSync(join(LEGAL_DIR, page), 'utf8')).not.toMatch(/\(\)\s*\d{7,}/);
  });

  it('privacy.html no longer says "rsearch"', () => {
    expect(readFileSync(join(LEGAL_DIR, 'privacy.html'), 'utf8')).not.toMatch(/\brsearch\b/i);
  });
});
