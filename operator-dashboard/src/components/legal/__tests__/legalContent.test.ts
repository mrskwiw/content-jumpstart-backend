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

/** Parse an HTML fragment the way the page renders it (jsdom). */
function parse(html: string): Document {
  return new DOMParser().parseFromString(`<body>${html}</body>`, 'text/html');
}

/** Whether every id in an aria-labelledby list names an element with text. */
function labelledByResolves(doc: Document, ids: string | null): boolean {
  if (!ids?.trim()) return false;
  return ids
    .trim()
    .split(/\s+/)
    .every((id) => Boolean(doc.getElementById(id)?.textContent?.trim()));
}

/** Links a screen reader would announce without a name. */
function namelessLinks(doc: Document): string[] {
  return [...doc.querySelectorAll('a[href]')]
    .filter(
      (a) =>
        !a.textContent?.trim() &&
        !a.getAttribute('aria-label')?.trim() &&
        !labelledByResolves(doc, a.getAttribute('aria-labelledby')) &&
        !a.getAttribute('title')?.trim()
    )
    .map((a) => a.outerHTML);
}

/** Ids used more than once. */
function duplicateIds(doc: Document): string[] {
  const ids = [...doc.querySelectorAll('[id]')].map((el) => el.id);
  return ids.filter((id, i) => ids.indexOf(id) !== i);
}

describe.each(pages)('legal page %s', (page) => {
  const doc = parse(fs.readFileSync(path.join(dir, page), 'utf8'));

  it('has no link without an accessible name', () => {
    expect(namelessLinks(doc)).toEqual([]);
  });

  it('has exactly one h1', () => {
    expect(doc.querySelectorAll('h1')).toHaveLength(1);
  });

  it('has no duplicate ids', () => {
    expect(duplicateIds(doc)).toEqual([]);
  });
});

const script = path.resolve(__dirname, '../../../../scripts/termlyLinks.mjs');

/** Run the cleanup script's two passes in a real Node ESM process (Jest can't import .mjs). */
function clean(input: string): string {
  const moduleUrl = 'file:///' + script.split(path.sep).join('/');
  const code = [
    'const m = await import(' + JSON.stringify(moduleUrl) + ');',
    'process.stdout.write(m.dedupeIds(m.fixEmptyLinks(' + JSON.stringify(input) + ')));',
  ].join(' ');
  const run = spawnSync(process.execPath, ['--input-type=module', '-e', code], {
    encoding: 'utf8',
  });
  if (run.stderr) throw new Error(run.stderr);
  return run.stdout;
}

describe('Termly cleanup (scripts/termlyLinks.mjs)', () => {
  it('keeps named fragment targets and drops nameless links', () => {
    const input =
      '<a name="_ynub0jdx8pob"></a><a href="#software"></a>' +
      '<a href="https://youradchoices.ca/"></a><a href="https://x.test/">X</a>' +
      '<span id="control">a</span><span id="control">b</span>';
    expect(clean(input)).toBe(
      '<a name="_ynub0jdx8pob"></a><a href="https://x.test/">X</a>' +
        '<span id="control">a</span><span>b</span>'
    );
  });

  it('keeps single-quoted targets and strips href from target-links', () => {
    expect(
      clean(`<a name='choices'></a><a id="choices2" href="#control"></a><a href='#x'></a>`)
    ).toBe(`<a name='choices'></a><a id="choices2"></a>`);
  });

  it('handles the edge cases the parser-based checks catch (Codex review of be97934)', () => {
    const named = '<a id="c1" href="/choices" aria-label="Manage privacy choices"></a>';
    expect(clean(named)).toBe(named);
    // A dangling aria-labelledby names nothing, so the page check flags it (3c2adbf).
    expect(namelessLinks(parse('<a href="/x" aria-labelledby="missing"></a>'))).toHaveLength(1);

    const out = parse(
      clean(
        '<a id="c2" href></a><a id="c3" data-rule="age > 18" href="#rights"></a>' +
          `<a id='c4'></a><h2 id="c4">Privacy choices</h2>`
      )
    );
    expect(namelessLinks(out)).toEqual([]);
    expect(duplicateIds(out)).toEqual([]);
    expect(out.getElementById('c2')).not.toBeNull();
    expect(out.getElementById('c3')).not.toBeNull();
  });

  it('keeps the Terms fragment targets that links point to', () => {
    const terms = fs.readFileSync(path.join(dir, 'terms.html'), 'utf8');
    for (const name of ['_ynub0jdx8pob', '_5hg7kgyv9l8z', '_6aa3gkhykvst', '_b6y29mp52qvx']) {
      expect(terms).toContain(`<a name="${name}"></a>`);
    }
  });
});

describe('cookies.html (QA-1223 #342)', () => {
  it('does not tell users to manage Flash cookies (Flash reached end of life in 2020)', () => {
    const html = fs.readFileSync(path.join(dir, 'cookies.html'), 'utf8');
    expect(html).not.toMatch(/flash/i);
    expect(html).not.toMatch(/macromedia\.com/i);
  });
});
