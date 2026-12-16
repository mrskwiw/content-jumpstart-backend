// a11y-005: Termly exports some links with no text. A text-less link was invisible on
// the page, so removing it changes nothing a sighted reader sees and leaves the legal
// copy as published; screen readers no longer announce a nameless link. Anchors with a
// name or id are fragment targets (e.g. /terms#_ynub0jdx8pob) and are kept (Codex
// review of 4a72a49: showing hosts instead put opt-out links under the wrong region
// and surfaced Termly request forms the published copy doesn't show).

const EMPTY_LINK = /<a\s([^>]*)>(?:\s|<br\s*\/?>)*<\/a>/gi;

/**
 * Remove text-less hyperlinks, keeping fragment targets.
 * @param {string} input HTML fragment
 * @returns {string} HTML whose links all have text
 */
export function fixEmptyLinks(input) {
  return input.replace(EMPTY_LINK, (match, attrs) =>
    /\b(name|id)="/i.test(attrs) ? match : ''
  );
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
