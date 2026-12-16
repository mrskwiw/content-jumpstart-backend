/**
 * a11y-005 (TODO.md, 2026-09-19 audit): the Termly exports had 49 links with no
 * accessible name. a11y-006: privacy.html had duplicate ids. Codex review of
 * 4a72a49: named fragment targets must survive the cleanup.
 */
import { describe, it, expect } from '@jest/globals';
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';

const dir = path.resolve(__dirname, '../../../content/legal');
const pages = ['terms.html', 'cookies.html', 'privacy.html'];

describe.each(pages)('legal page %s', (page) => {
  const html = fs.readFileSync(path.join(dir, page), 'utf8');

  it('has no hyperlink without text', () => {
    const empty = html.match(/<a\s[^>]*\bhref="[^>]*>(?:\s|<br\s*\/?>)*<\/a>/gi);
    expect(empty).toBeNull();
  });

  it('has exactly one h1', () => {
    expect(html.match(/<h1[\s>]/gi)).toHaveLength(1);
  });

  it('has no duplicate ids', () => {
    const ids = [...html.matchAll(/\sid="([^"]+)"/g)].map((m) => m[1]);
    expect(ids.length).toBe(new Set(ids).size);
  });
});

describe('Termly cleanup (scripts/termlyLinks.mjs)', () => {
  it('keeps named fragment targets and drops nameless links', () => {
    const script = path.resolve(__dirname, '../../../../scripts/termlyLinks.mjs');
    const input =
      '<a name="_ynub0jdx8pob"></a><a href="#software"></a>' +
      '<a href="https://youradchoices.ca/"></a><a href="https://x.test/">X</a>' +
      '<span id="control">a</span><span id="control">b</span>';
    const moduleUrl = 'file:///' + script.split(path.sep).join('/');
    const code = [
      'const m = await import(' + JSON.stringify(moduleUrl) + ');',
      'process.stdout.write(m.dedupeIds(m.fixEmptyLinks(' + JSON.stringify(input) + ')));',
    ].join(' ');
    const run = spawnSync(process.execPath, ['--input-type=module', '-e', code], {
      encoding: 'utf8',
    });
    expect(run.stderr).toBe('');
    expect(run.stdout).toBe(
      '<a name="_ynub0jdx8pob"></a><a href="https://x.test/">X</a>' +
        '<span id="control">a</span><span>b</span>'
    );
  });

  it('keeps the Terms fragment targets that links point to', () => {
    const terms = fs.readFileSync(path.join(dir, 'terms.html'), 'utf8');
    for (const name of ['_ynub0jdx8pob', '_5hg7kgyv9l8z', '_6aa3gkhykvst', '_b6y29mp52qvx']) {
      expect(terms).toContain(`<a name="${name}"></a>`);
    }
  });
});
