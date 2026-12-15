// a11y-005: Termly exports some links with no text. A text-less in-page anchor is an
// invisible duplicate, so it is dropped. A text-less external link would hide a real
// destination (e.g. the ad opt-out sites), so its address becomes the link text.

/**
 * Drop text-less in-page anchors and give text-less external links their host as text.
 * @param {string} input HTML fragment
 * @returns {string} HTML with no empty links
 */
export function fixEmptyLinks(input) {
  return input.replace(/<a\s([^>]*)>(?:\s|<br\s*\/?>)*<\/a>/gi, (_m, attrs) => {
    const href = /href="([^"]*)"/i.exec(attrs)?.[1] ?? '';
    if (!/^https?:\/\//i.test(href)) return '';
    const label = href.replace(/^https?:\/\//i, '').replace(/[/?#].*$/, '');
    return `<a ${attrs}>${label}</a>`;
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
