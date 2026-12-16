// Accessibility cleanup for Termly legal exports (a11y-005, a11y-006).
//
// A text-less link was invisible on the page, so removing it leaves the published
// legal copy unchanged while screen readers stop announcing a nameless link.
// - An anchor with a name or id is a fragment target (e.g. /terms#_ynub0jdx8pob):
//   it is kept, and loses its href only if it has no accessible name.
// - A link named by aria-label, aria-labelledby or title is left alone.
// These are regexes over Termly's regular export, not a general HTML parser. The
// jsdom-based test in src/components/legal/__tests__/legalContent.test.ts is the
// backstop: it parses each checked-in page and fails on any nameless link or
// duplicate id (Codex reviews of 3ddfc8d and be97934).

const ATTRS = String.raw`((?:[^>"']|"[^"]*"|'[^']*')*)`; // attributes; a quoted '>' is allowed
const EMPTY_LINK = new RegExp(String.raw`<a(\s${ATTRS})>(?:\s|<br\s*\/?>)*<\/a>`, 'gi');
const VALUE = String.raw`(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'>]+))`;
const TARGET_ATTR = new RegExp(String.raw`(?:^|\s)(?:name|id)${VALUE}`, 'i');
const NAMED_ATTR = new RegExp(String.raw`(?:^|\s)(?:aria-label|aria-labelledby|title)${VALUE}`, 'i');
const HREF = String.raw`(?:^|\s)href${VALUE}?(?=\s|$)`; // valueless `href` too

/**
 * Remove text-less hyperlinks; keep fragment targets and links named another way.
 * @param {string} input HTML fragment
 * @returns {string} HTML whose links all have an accessible name
 */
export function fixEmptyLinks(input) {
  return input.replace(EMPTY_LINK, (match, attrs) => {
    if (NAMED_ATTR.test(attrs)) return match;
    const hasHref = new RegExp(HREF, 'i').test(attrs);
    if (!TARGET_ATTR.test(attrs)) return hasHref ? '' : match;
    if (!hasHref) return match;
    return `<a ${attrs.replace(new RegExp(HREF, 'gi'), '').trim()}></a>`;
  });
}

/**
 * Keep the first element with each id and drop the id from later repeats (a11y-006).
 * Termly repeats `id="control"` on every privacy-policy heading; nothing links to them.
 * Both quote styles count, so a single-quoted repeat can't shadow a later heading.
 * @param {string} input HTML fragment
 * @returns {string} HTML with unique ids
 */
export function dedupeIds(input) {
  const seen = new Set();
  return input.replace(/\sid\s*=\s*(?:"([^"]*)"|'([^']*)')/gi, (match, dq, sq) => {
    const id = dq ?? sq;
    if (seen.has(id)) return '';
    seen.add(id);
    return match;
  });
}
