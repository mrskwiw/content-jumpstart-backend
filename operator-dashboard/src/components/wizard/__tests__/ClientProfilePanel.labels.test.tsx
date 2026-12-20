import { describe, it, expect } from '@jest/globals';
import { screen } from '@testing-library/react';
import { renderWithProviders as render } from '@/__tests__/setup/test-utils';
import { ClientProfilePanel } from '../ClientProfilePanel';

/** Bug #305: the create-client / wizard profile fields had labels with no programmatic link. */
describe('ClientProfilePanel field labels (#305)', () => {
  it.each([
    [/company \/ business name/i, 'textbox'],
    [/founder \/ primary voice name/i, 'textbox'],
    [/^industry$/i, 'textbox'],
    [/^location$/i, 'textbox'],
    [/business description/i, 'textbox'],
    [/tone preference/i, 'combobox'],
    [/tone to avoid/i, 'textbox'],
    [/data & statistics usage/i, 'combobox'],
    [/primary call to action/i, 'textbox'],
  ])('exposes %s by label', (name, role) => {
    render(<ClientProfilePanel />);
    expect(screen.getByRole(role, { name })).toBeInTheDocument();
  });

  it('leaves no input, textarea or select without an accessible name', () => {
    const { container } = render(<ClientProfilePanel />);
    const unnamed = Array.from(
      container.querySelectorAll<HTMLElement>('input, textarea, select')
    ).filter((el) => {
      if ((el as HTMLInputElement).type === 'hidden' || (el as HTMLInputElement).type === 'file') return false;
      const labelled = (el as HTMLInputElement).labels && (el as HTMLInputElement).labels!.length > 0;
      return !labelled && !el.getAttribute('aria-label') && !el.getAttribute('aria-labelledby');
    });
    expect(unnamed.map((el) => el.outerHTML.slice(0, 80))).toEqual([]);
  });
});
