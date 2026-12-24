/** QA-1223 Clients fixes on the create-profile form (issue-025/026/055/056/060). */
import { describe, it, expect, jest } from '@jest/globals';
import { screen, fireEvent, waitFor } from '@testing-library/react';
import { renderWithProviders as render } from '@/__tests__/setup/test-utils';
import { ClientProfilePanel } from '../ClientProfilePanel';
import { clientResearchApi } from '@/api/clientResearch';

const LONG_DESC =
  'We sell workflow software that helps small agencies plan, approve and publish client content.';
const VALID = {
  companyName: 'Acme',
  industry: 'SaaS',
  businessDescription: LONG_DESC,
  idealCustomer: 'B2B SaaS marketing teams of 5-50 people',
};

describe('ClientProfilePanel server errors (issue-026)', () => {
  it('server 422 shows the field error inline and in the summary, not an alert()', async () => {
    const alertSpy = jest.spyOn(window, 'alert').mockImplementation(() => undefined);
    const errSpy = jest.spyOn(console, 'error').mockImplementation(() => undefined);
    const onSave = jest.fn<() => Promise<void>>().mockRejectedValue({
      response: {
        status: 422,
        data: { detail: [{ loc: ['body', 'name'], msg: 'String should have at most 255 characters' }] },
      },
    });
    render(<ClientProfilePanel onSave={onSave} initialData={VALID} />);
    fireEvent.click(screen.getByRole('button', { name: /save profile/i }));

    const summary = await screen.findByRole('alert');
    expect(summary).toHaveTextContent('String should have at most 255 characters');
    expect(document.getElementById('profile-companyName')).toHaveAttribute('aria-invalid', 'true');
    expect(alertSpy).not.toHaveBeenCalled();
    alertSpy.mockRestore();
    errSpy.mockRestore();
  });

  it('limits the company name input to 255 characters', () => {
    render(<ClientProfilePanel />);
    expect(document.getElementById('profile-companyName')).toHaveAttribute('maxLength', '255');
  });
});

describe('ClientProfilePanel stale validation (issue-055)', () => {
  it('clears a field error and the banner as soon as that field is edited', async () => {
    render(<ClientProfilePanel onSave={jest.fn<() => Promise<void>>()} initialData={{ companyName: 'Acme', industry: 'SaaS' }} />);
    fireEvent.click(screen.getByRole('button', { name: /save profile/i }));
    await screen.findByRole('alert');

    fireEvent.change(document.getElementById('profile-businessDescription') as HTMLElement, { target: { value: LONG_DESC } });
    expect(document.getElementById('profile-businessDescription')).not.toHaveAttribute('aria-invalid');
    expect(screen.getByRole('alert')).not.toHaveTextContent(/business description/i);

    fireEvent.change(document.getElementById('profile-idealCustomer') as HTMLElement, { target: { value: VALID.idealCustomer } });
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('does not point at a button that does not exist', async () => {
    render(<ClientProfilePanel onSave={jest.fn<() => Promise<void>>()} initialData={{}} />);
    fireEvent.click(screen.getByRole('button', { name: /save profile/i }));
    await screen.findByRole('alert');
    expect(document.body.textContent).not.toMatch(/Save Client Profile/);
  });
});

describe('Research button explanation (issue-056)', () => {
  it('names both inputs when company name and location are missing', () => {
    render(<ClientProfilePanel initialData={{}} />);
    fireEvent.click(screen.getByRole('button', { name: /research this client/i }));
    const btn = screen.getByRole('button', { name: /research — 200 credits/i });
    expect(btn).toBeDisabled();
    expect(btn).toHaveAttribute('title', 'Needs company name and location');
    expect(screen.getByText('Needs company name and location')).toBeInTheDocument();
  });

  it('names only location when only location is missing', () => {
    render(<ClientProfilePanel initialData={{ companyName: 'Acme', industry: 'SaaS' }} />);
    fireEvent.click(screen.getByRole('button', { name: /research this client/i }));
    const btn = screen.getByRole('button', { name: /research — 200 credits/i });
    expect(btn).toBeDisabled();
    expect(btn).toHaveAttribute('title', 'Needs location');
    expect(screen.getByText('Needs location')).toBeInTheDocument();
    expect(screen.queryByText(/company name/i, { selector: 'p' })).not.toBeInTheDocument();
  });

  it('shows no explanation once the inputs are present', () => {
    render(<ClientProfilePanel initialData={{ companyName: 'Acme', location: 'Austin, TX' }} />);
    fireEvent.click(screen.getByRole('button', { name: /research this client/i }));
    expect(screen.queryByText(/^Needs /)).not.toBeInTheDocument();
  });
});

describe('Keywords (issue-060)', () => {
  it('rejects a keyword that differs only in case', () => {
    render(<ClientProfilePanel initialData={{ keywords: ['seo'] }} />);
    const input = document.getElementById('profile-keyword') as HTMLInputElement;
    fireEvent.change(input, { target: { value: 'SEO' } });
    fireEvent.click(input.nextElementSibling as HTMLElement);
    expect(screen.queryByText('SEO', { selector: 'span' })).not.toBeInTheDocument();
    expect(screen.getByText(/already added/i)).toBeInTheDocument();
    expect(screen.getByText(/1\/5 keywords/)).toBeInTheDocument();
  });
});

describe('Keyword merge from research (issue-060)', () => {
  it('does not add a researched keyword that differs only in case', async () => {
    jest.spyOn(clientResearchApi, 'researchBrief').mockResolvedValue({
      brief: { keywords: ['SEO', 'Content Marketing'] },
      raw: {},
      confidence: {},
      sources: [],
    } as never);
    render(<ClientProfilePanel initialData={{ companyName: 'Acme', location: 'Austin', keywords: ['seo'] }} />);
    fireEvent.click(screen.getByRole('button', { name: /research this client/i }));
    fireEvent.click(screen.getByRole('button', { name: /research — 200 credits/i }));
    fireEvent.click(await screen.findByRole('button', { name: /apply to profile/i }));
    expect(await screen.findByText(/2\/5 keywords/)).toBeInTheDocument();
    expect(screen.queryByText('SEO', { selector: 'span' })).not.toBeInTheDocument();
  });
});

describe('Dirty tracking (issue-060)', () => {
  it('reports dirty once a field is edited', async () => {
    const onDirtyChange = jest.fn<(d: boolean) => void>();
    render(<ClientProfilePanel onDirtyChange={onDirtyChange} />);
    fireEvent.change(document.getElementById('profile-companyName') as HTMLElement, { target: { value: 'A' } });
    await waitFor(() => expect(onDirtyChange).toHaveBeenLastCalledWith(true));
  });
});
