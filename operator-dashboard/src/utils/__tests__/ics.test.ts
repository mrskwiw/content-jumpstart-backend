import { describe, it, expect } from '@jest/globals';
import { buildIcs, escapeIcsText, foldIcsLine, type IcsItem } from '../ics';

const item = (over: Partial<IcsItem> = {}): IcsItem => ({
  uid: 'sp1',
  title: 'Launch post',
  start: '2026-12-20T15:30:00Z',
  description: 'Body',
  ...over,
});

describe('escapeIcsText', () => {
  it('escapes backslash, semicolon, comma and newlines', () => {
    expect(escapeIcsText('a\\b;c,d\ne\r\nf')).toBe('a\\\\b\\;c\\,d\\ne\\nf');
  });
});

describe('foldIcsLine', () => {
  it('leaves short lines alone and folds long ones at 75 octets with a leading space', () => {
    expect(foldIcsLine('SHORT')).toBe('SHORT');
    const folded = foldIcsLine('X'.repeat(200));
    const parts = folded.split('\r\n');
    expect(parts.length).toBeGreaterThan(2);
    expect(parts[0]).toHaveLength(75);
    expect(parts[1].startsWith(' ')).toBe(true);
    expect(parts.map((p, i) => (i ? p.slice(1) : p)).join('')).toBe('X'.repeat(200));
  });
});

/** Independent UTF-8 octet count (encodeURIComponent yields %XX per octet). */
const octets = (s: string): number => encodeURIComponent(s).replace(/%[0-9A-F]{2}/g, 'x').length;

describe('foldIcsLine multibyte handling (RFC 5545 octets, never split a code point)', () => {
  const samples: Array<[string, string]> = [
    ['emoji', '🚀 Launch ✅ '.repeat(12)],
    ['accented', 'café naïve résumé '.repeat(12)],
    ['CJK', '日本語のテキスト投稿 '.repeat(12)],
    ['ZWJ sequence', '👩‍👩‍👧‍👦 family '.repeat(12)],
  ];

  it.each(samples)('folds %s text so every physical line is at most 75 octets and no code point is split', (_name, text) => {
    const folded = foldIcsLine(text);
    const lines = folded.split('\r\n');
    expect(lines.length).toBeGreaterThan(1);
    for (const line of lines) {
      expect(octets(line)).toBeLessThanOrEqual(75);
    }
    expect(folded).not.toContain('�');
    const unfolded = lines.map((l, i) => (i ? l.slice(1) : l)).join('');
    expect(unfolded).toBe(text);
    for (const line of lines.slice(1)) expect(line.startsWith(' ')).toBe(true);
  });

  it('does not split a surrogate pair at the fold boundary', () => {
    // 74 ASCII chars put the emoji's two UTF-16 units across the 75-unit cut a slice would make.
    // The 4-octet emoji does not fit in the remaining octet, so it moves whole to the continuation.
    const text = 'a'.repeat(74) + '🚀' + 'b'.repeat(20);
    const lines = foldIcsLine(text).split('\r\n');
    expect(lines[0]).toBe('a'.repeat(74));
    expect(lines[1]).toBe(' 🚀' + 'b'.repeat(20));
  });

  it('fills a first line exactly to 75 octets when a multibyte character ends on the boundary', () => {
    const text = 'a'.repeat(71) + '🚀' + 'b'.repeat(10);
    const lines = foldIcsLine(text).split('\r\n');
    expect(lines[0]).toBe('a'.repeat(71) + '🚀');
    expect(octets(lines[0])).toBe(75);
    expect(lines[1]).toBe(' ' + 'b'.repeat(10));
  });
});

describe('buildIcs', () => {
  it('wraps output in VCALENDAR with CRLF line endings', () => {
    const out = buildIcs([item()], new Date('2026-12-19T00:00:00Z'));
    expect(out.startsWith('BEGIN:VCALENDAR\r\n')).toBe(true);
    expect(out.endsWith('END:VCALENDAR\r\n')).toBe(true);
    expect(out).toContain('VERSION:2.0');
    expect(out).toContain('PRODID:');
    expect(out.replace(/\r\n/g, '')).not.toMatch(/[\r\n]/);
  });

  it('emits exactly one VEVENT per item with UTC start/end', () => {
    const out = buildIcs([item(), item({ uid: 'sp2', title: 'Two' })], new Date('2026-12-19T00:00:00Z'));
    expect(out.match(/BEGIN:VEVENT/g)).toHaveLength(2);
    expect(out.match(/END:VEVENT/g)).toHaveLength(2);
    expect(out).toContain('UID:sp1@content-jumpstart');
    expect(out).toContain('DTSTART:20261220T153000Z');
    expect(out).toContain('DTEND:20261220T160000Z');
    expect(out).toContain('DTSTAMP:20261219T000000Z');
  });

  it('escapes user text in SUMMARY and DESCRIPTION', () => {
    const out = buildIcs([item({ title: 'Hi, there; ok', description: 'line1\nline2' })]);
    expect(out).toContain('SUMMARY:Hi\\, there\\; ok');
    expect(out).toContain('DESCRIPTION:line1\\nline2');
  });

  it('produces an empty but valid calendar for no items', () => {
    const out = buildIcs([]);
    expect(out).not.toContain('BEGIN:VEVENT');
    expect(out).toContain('END:VCALENDAR');
  });

  it('skips items with an unparseable start', () => {
    const out = buildIcs([item({ start: 'garbage' })]);
    expect(out).not.toContain('BEGIN:VEVENT');
  });
});
