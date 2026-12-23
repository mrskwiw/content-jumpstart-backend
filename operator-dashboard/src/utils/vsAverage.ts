/** Largest percentage shown as a number; anything above reads as ">+500%". */
const MAX_SHOWN_PCT = 500;

/**
 * Label comparing today's count with the daily average, e.g. "+20% vs avg".
 *
 * BUGS #280: the Audit Trail divided by an average of 0 and showed "+NaN% vs avg",
 * and it always prefixed "+", so a below-average day read "+-50%".
 *
 * @param today - Events today
 * @param average - Average events per day
 * @returns A signed percentage label, or a plain note when there's no baseline
 */
export function vsAverageLabel(today: number, average: number): string {
  if (!Number.isFinite(average) || average <= 0 || !Number.isFinite(today)) {
    return 'No daily average yet';
  }
  const pct = Math.round((today / average - 1) * 100);
  // A tiny baseline makes the ratio meaningless ("+2900%"); say so instead (Bug #314).
  if (pct > MAX_SHOWN_PCT) return `>+${MAX_SHOWN_PCT}% vs avg`;
  return `${pct > 0 ? '+' : ''}${pct}% vs avg`;
}
