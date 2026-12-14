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
  const totalInput = inputTokens + cacheCreationTokens + cacheReadTokens;
  return totalInput > 0 ? (cacheReadTokens / totalInput) * 100 : 0;
}
