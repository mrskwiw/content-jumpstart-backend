/**
 * a11y-005 (TODO.md, 2026-09-19 audit): the Termly exports had 49 links with no
 * accessible name. a11y-006: privacy.html had duplicate ids.
 */
import { describe, it, expect } from '@jest/globals';
import fs from 'node:fs';
import path from 'node:path';

const dir = path.resolve(__dirname, '../../../content/legal');
const pages = ['terms.html', 'cookies.html', 'privacy.html'];

describe.each(pages)('legal page %s', (page) => {
  const html = fs.readFileSync(path.join(dir, page), 'utf8');

  it('has no link without text', () => {
    expect(html.match(/<a\s[^>]*>(?:\s|<br\s*\/?>)*<\/a>/gi)).toBeNull();
  });

  it('has exactly one h1', () => {
    expect(html.match(/<h1[\s>]/gi)).toHaveLength(1);
  });

  it('has no duplicate ids', () => {
    const ids = [...html.matchAll(/\sid="([^"]+)"/g)].map((m) => m[1]);
    expect(ids.length).toBe(new Set(ids).size);
  });
});
