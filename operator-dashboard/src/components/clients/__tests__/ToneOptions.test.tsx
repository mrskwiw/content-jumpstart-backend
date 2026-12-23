import { describe, it, expect, jest } from '@jest/globals';
import { screen, within } from '@testing-library/react';
import { renderWithProviders } from '@/__tests__/setup/test-utils';
import { ClientProfilePanel } from '@/components/wizard/ClientProfilePanel';
import { EditClientDialog } from '../EditClientDialog';
import { TONE_OPTIONS } from '@/config/tones';
import type { Client } from '@/types/domain';

const client = { id: 'c1', name: 'Acme', createdAt: '2026-01-01T00:00:00Z' } as unknown as Client;

function optionValues(select: HTMLElement): string[] {
  return within(select)
    .getAllByRole('option')
    .map((o) => (o as HTMLOptionElement).value)
    .filter((v) => v !== '');
}

describe('Tone options (Bug #307)', () => {
  it('Create and Edit offer the same tones', () => {
    const create = renderWithProviders(<ClientProfilePanel />);
    const createSelect = create.container.querySelector('#profile-tonePreference') as HTMLElement;
    const createTones = optionValues(createSelect);
    create.unmount();

    renderWithProviders(
      <EditClientDialog client={client} open onClose={jest.fn()} onSubmit={jest.fn()} />
    );
    const editTones = optionValues(screen.getByLabelText('Tone Preference'));

    expect(createTones).toEqual([...TONE_OPTIONS]);
    expect(editTones).toEqual([...TONE_OPTIONS]);
  });
});
