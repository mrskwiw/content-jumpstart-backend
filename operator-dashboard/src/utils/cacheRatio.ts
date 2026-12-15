/**
 * Share of all input tokens that were served from the prompt cache, as a percentage.
 *
 * Anthropic's `input_tokens` excludes cache reads and cache writes, so the total input
 * is input + cache creation + cache read. Dividing cache reads by input + output (the
 * old formula) mixed in output tokens and left out the cached reads, so heavily cached
 * runs showed impossible figures like 481.8% (BUGS #277).
 *
 * @param inputTokens - Uncached input tokens
 * @param cacheCreationTokens - Tokens written to the cache
 * @param cacheReadTokens - Tokens read from the cache
 * @returns 0–100; 0 when there was no input
 */
export function cacheHitPercent(
  inputTokens: number,
  cacheCreationTokens: number,
  cacheReadTokens: number
): number {
  // Malformed counters (negative, NaN, Infinity) count as 0, never an impossible %.
  const clean = (n: number) => (Number.isFinite(n) && n > 0 ? n : 0);
  const read = clean(cacheReadTokens);
  const totalInput = clean(inputTokens) + clean(cacheCreationTokens) + read;
  return totalInput > 0 ? (read / totalInput) * 100 : 0;
}
