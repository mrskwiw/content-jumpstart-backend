/** An item that can be exported as an iCalendar VEVENT. */
export interface IcsItem {
  /** Stable unique id (the scheduled-post id). */
  uid: string;
  title: string;
  /** ISO-8601 start instant. */
  start: string;
  description?: string;
}

const CRLF = '\r\n';
const EVENT_MINUTES = 30;

/** Escapes TEXT per RFC 5545 section 3.3.11 (backslash, semicolon, comma, newline). */
export function escapeIcsText(value: string): string {
  return value
    .replace(/\\/g, '\\\\')
    .replace(/;/g, '\\;')
    .replace(/,/g, '\\,')
    .replace(/\r\n|\r|\n/g, '\\n');
}

/** UTF-8 octet length of a single Unicode code point (1 to 4 octets). */
function utf8Octets(codePoint: string): number {
  const cp = codePoint.codePointAt(0) ?? 0;
  if (cp < 0x80) return 1;
  if (cp < 0x800) return 2;
  if (cp < 0x10000) return 3;
  return 4;
}

/**
 * Folds a content line per RFC 5545 section 3.1: lines are at most 75 UTF-8 octets, and
 * continuation lines start with a single space that counts toward the 75. Folding happens
 * between code points, so surrogate pairs and multibyte characters are never split.
 */
export function foldIcsLine(line: string): string {
  const parts: string[] = [];
  let current = '';
  let octets = 0;
  let limit = 75;
  for (const codePoint of line) {
    const size = utf8Octets(codePoint);
    if (octets + size > limit) {
      parts.push(current);
      current = '';
      octets = 0;
      limit = 74;
    }
    current += codePoint;
    octets += size;
  }
  parts.push(current);
  return parts.map((part, i) => (i === 0 ? part : ' ' + part)).join(CRLF);
}

/** Formats a Date as an iCalendar UTC date-time (e.g. 20261220T153000Z). */
function icsUtc(date: Date): string {
  return date.toISOString().replace(/[-:]/g, '').replace(/\.\d{3}/, '');
}

/**
 * Builds an RFC 5545 calendar with one VEVENT per item (30-minute duration).
 * Items whose start cannot be parsed are skipped rather than emitted invalid.
 *
 * @param items Items to export.
 * @param now Clock for DTSTAMP (injectable for tests).
 */
export function buildIcs(items: IcsItem[], now: Date = new Date()): string {
  const lines: string[] = ['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//Content Jumpstart//Calendar//EN', 'CALSCALE:GREGORIAN'];
  for (const it of items) {
    const start = new Date(it.start);
    if (Number.isNaN(start.getTime())) continue;
    const end = new Date(start.getTime() + EVENT_MINUTES * 60_000);
    lines.push(
      'BEGIN:VEVENT',
      `UID:${it.uid}@content-jumpstart`,
      `DTSTAMP:${icsUtc(now)}`,
      `DTSTART:${icsUtc(start)}`,
      `DTEND:${icsUtc(end)}`,
      `SUMMARY:${escapeIcsText(it.title)}`,
    );
    if (it.description) lines.push(`DESCRIPTION:${escapeIcsText(it.description)}`);
    lines.push('END:VEVENT');
  }
  lines.push('END:VCALENDAR');
  return lines.map(foldIcsLine).join(CRLF) + CRLF;
}

/** Serializes items to .ics and triggers a browser download. */
export function downloadIcs(items: IcsItem[], filename = 'content-calendar.ics'): void {
  const blob = new Blob([buildIcs(items)], { type: 'text/calendar;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}
