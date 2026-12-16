// a11y-005: Termly exports some links with no text. A text-less link was invisible on
// the page, so removing it changes nothing a sighted reader sees and leaves the legal
// copy as published; screen readers no longer announce a nameless link. Anchors with a
// name or id are fragment targets (e.g. /terms#_ynub0jdx8pob) and are kept (Codex
// review of 4a72a49: showing hosts instead put opt-out links under the wrong region
// and surfaced Termly request forms the published copy doesn't show).

const EMPTY_LINK = /<a\s([^>]*)>(?:\s|<br\s*\/?>)*<\/a>/gi;
const TARGET_ATTR = /(?:^|\s)(?:name|id)\s*=\s*("[^"]*"|'[^']*'|[^\s"'>]+)/i;
const HREF_ATTR = /(?:^|\s)href\s*=\s*("[^"]*"|'[^']*'|[^\s"'>]+)/gi;

/**
 * Remove text-less hyperlinks, keeping fragment targets. An empty anchor that is
 * both a target and a link keeps the target and loses its href, so it is no
 * longer a nameless tab stop (Codex review of 3ddfc8d).
 * @param {string} input HTML fragment
 * @returns {string} HTML whose links all have text
 */
export function fixEmptyLinks(input) {
  return input.replace(EMPTY_LINK, (match, attrs) => {
    if (!TARGET_ATTR.test(attrs)) return '';
    const kept = attrs.replace(HREF_ATTR, '').trim();
    return kept === attrs.trim() ? match : `<a ${kept}></a>`;
  });
}

/**
 * Keep the first element with each id and drop the id from later repeats (a11y-006).
 * Termly repeats `id="control"` on every privacy-policy heading; nothing links to them.
 * @param {string} input HTML fragment
 * @returns {string} HTML with unique ids
 */
export function dedupeIds(input) {
  const seen = new Set();
  return input.replace(/\sid="([^"]+)"/g, (match, id) => {
    if (seen.has(id)) return '';
    seen.add(id);
    return match;
  });
}
