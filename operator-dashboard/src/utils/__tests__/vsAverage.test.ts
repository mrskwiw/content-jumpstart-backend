import { vsAverageLabel } from '../vsAverage';

describe('vsAverageLabel (BUGS #280)', () => {
  it('has no NaN when there is no average yet', () => {
    expect(vsAverageLabel(0, 0)).toBe('No daily average yet');
    expect(vsAverageLabel(3, NaN)).toBe('No daily average yet');
  });

  it('does not print absurd percentages from a tiny baseline (Bug #314)', () => {
    expect(vsAverageLabel(29, 1)).toBe('>+500% vs avg');
    expect(vsAverageLabel(60, 10)).toBe('+500% vs avg');
  });

  it('signs the percentage correctly', () => {
    expect(vsAverageLabel(12, 10)).toBe('+20% vs avg');
    expect(vsAverageLabel(5, 10)).toBe('-50% vs avg');
    expect(vsAverageLabel(10, 10)).toBe('0% vs avg');
  });
});
