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

/** Folds a content line to 75 characters per RFC 5545 section 3.1 (continuations start with a space). */
export function foldIcsLine(line: string): string {
  if (line.length <= 75) return line;
  const parts: string[] = [line.slice(0, 75)];
  for (let i = 75; i < line.length; i += 74) parts.push(' ' + line.slice(i, i + 74));
  return parts.join(CRLF);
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
