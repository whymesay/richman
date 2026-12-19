// Decompose 100 × numerator / denominator by averaging both substitution
// orders. The two effects split the interaction equally (percentage points).
export function ratioChange(before: number, after: number, from: number, to: number) {
  return {
    numeratorPp: (after - before) * (1 / from + 1 / to) * 50,
    denominatorPp: (before + after) * (1 / to - 1 / from) * 50,
    changePp: (after / to - before / from) * 100,
  };
}
