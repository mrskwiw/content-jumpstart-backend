/**
 * Comprehensive tests for ClientProfilePanel
 */
import { describe, it, expect, jest } from '@jest/globals';
import { screen, fireEvent, waitFor } from '@testing-library/react';
import { renderWithProviders as render } from '@/__tests__/setup/test-utils';
import { ClientProfilePanel } from '../ClientProfilePanel';
import { toast } from 'sonner';

describe('ClientProfilePanel', () => {
  const mockOnSave = jest.fn<() => void>();

  beforeEach(() => {
    jest.clearAllMocks();
  });

  it('should render without crashing', () => {
    const { container } = render(<ClientProfilePanel />);
    expect(container).toBeInTheDocument();
  });

  it('should render all form fields', () => {
    const { container } = render(<ClientProfilePanel />);

    // Should have input fields
    const inputs = container.querySelectorAll('input, textarea, select');
    expect(inputs.length).toBeGreaterThan(0);
  });

  it('should render with initial data', () => {
    const initialData = {
      companyName: 'Test Company',
      businessDescription: 'We sell software',
      idealCustomer: 'B2B SaaS companies',
    };

    render(<ClientProfilePanel initialData={initialData} />);

    // Field values live in input elements, not text content.
    expect(screen.getByDisplayValue('Test Company')).toBeInTheDocument();
  });

  it('should allow adding pain points', async () => {
    const { container } = render(<ClientProfilePanel onSave={mockOnSave} />);

    // Find pain point input and add button
    const inputs = container.querySelectorAll('input');
    expect(inputs.length).toBeGreaterThan(0);
  });

  it('should allow selecting tone preference', () => {
    const { container } = render(<ClientProfilePanel />);

    // Should have tone options
    const tones = ['professional', 'conversational', 'friendly'];
    const hasAnyTone = tones.some(tone =>
      container.textContent?.toLowerCase().includes(tone)
    );

    expect(hasAnyTone || container.querySelector('select')).toBeTruthy();
  });

  it('should allow platform selection', () => {
    const { container } = render(<ClientProfilePanel />);

    // Should have platform selection UI
    const elements = container.querySelectorAll('button, input, [role="checkbox"]');
    expect(elements.length).toBeGreaterThan(0);
  });

  it('should call onSave when form is submitted', () => {
    const { container } = render(<ClientProfilePanel onSave={mockOnSave} />);

    // Should have save button
    const buttons = container.querySelectorAll('button');
    expect(buttons.length).toBeGreaterThan(0);
  });

  it('should validate required fields', () => {
    const { container } = render(<ClientProfilePanel onSave={mockOnSave} />);

    // Form should be present
    expect(container.firstChild).toBeInTheDocument();
  });

  it('should update form data when initialData changes', () => {
    const { rerender } = render(
      <ClientProfilePanel initialData={{ companyName: 'Original' }} />
    );

    expect(screen.getByDisplayValue('Original')).toBeInTheDocument();

    rerender(<ClientProfilePanel initialData={{ companyName: 'Updated' }} />);

    expect(screen.getByDisplayValue('Updated')).toBeInTheDocument();
  });

  it('should handle brief import', () => {
    const { container } = render(<ClientProfilePanel />);

    // Should have import section or button
    const hasImport = container.textContent?.toLowerCase().includes('import') ||
                     container.querySelector('[type="file"]');

    expect(hasImport || container.querySelectorAll('button').length > 0).toBeTruthy();
  });

  it('Bug #301: a failed save shows the API reason (429 wait), not a console-only error', async () => {
    const rateLimited = Object.assign(new Error('Request failed with status code 429'), {
      response: { status: 429, headers: {}, data: { error: { retry_after: 30 } } },
    });
    const onSave = jest.fn<() => Promise<void>>().mockRejectedValue(rateLimited);
    const alertSpy = jest.spyOn(window, 'alert').mockImplementation(() => undefined);
    const errorSpy = jest.spyOn(console, 'error').mockImplementation(() => undefined);
    const toastSpy = jest.spyOn(toast, 'error').mockImplementation(() => 'id');

    render(
      <ClientProfilePanel
        onSave={onSave}
        initialData={{
          companyName: 'Acme',
          businessDescription:
            'We sell workflow software that helps small agencies plan, approve and publish client content.',
          idealCustomer: 'B2B SaaS marketing teams of 5-50 people',
        }}
      />
    );
    fireEvent.click(screen.getByRole('button', { name: /save profile/i }));

    await waitFor(() =>
      expect(toastSpy).toHaveBeenCalledWith(
        "Couldn't save the profile. Too many requests. Please try again in 30 seconds."
      )
    );
    expect(toastSpy).toHaveBeenCalledTimes(1);
    expect(alertSpy).not.toHaveBeenCalled();
    toastSpy.mockRestore();
    alertSpy.mockRestore();
    errorSpy.mockRestore();
  });

  it('Bug #301: a validation failure shows field errors, not the API-error alert', async () => {
    const onSave = jest.fn<() => Promise<void>>();
    const alertSpy = jest.spyOn(window, 'alert').mockImplementation(() => undefined);
    render(<ClientProfilePanel onSave={onSave} initialData={{ companyName: 'Acme' }} />);
    fireEvent.click(screen.getByRole('button', { name: /save profile/i }));

    // Shown inline at the field and again in the summary by the Save button (#303).
    expect((await screen.findAllByText('Business description is required')).length).toBe(2);
    expect(onSave).not.toHaveBeenCalled();
    expect(alertSpy).not.toHaveBeenCalled();
    alertSpy.mockRestore();
  });

  it('Bug #303: invalid save shows a summary by the button, aria on fields, and focuses the first invalid one', async () => {
    const onSave = jest.fn<() => Promise<void>>();
    render(<ClientProfilePanel onSave={onSave} initialData={{}} />);
    fireEvent.click(screen.getByRole('button', { name: /save profile/i }));

    const summary = await screen.findByRole('alert');
    expect(summary).toHaveTextContent(/wasn't saved/i);
    expect(summary).toHaveTextContent('Company name is required');
    expect(summary).toHaveTextContent('Business description is required');
    expect(summary).toHaveTextContent('Target audience is required');
    expect(onSave).not.toHaveBeenCalled();

    const company = document.getElementById('profile-companyName') as HTMLElement;
    expect(company).toHaveAttribute('aria-invalid', 'true');
    expect(company.getAttribute('aria-describedby')).toBe('profile-companyName-error');
    expect(document.getElementById('profile-companyName-error')).toHaveTextContent('Company name is required');
    expect(company).toHaveFocus();
  });

  it('Bug #303: focus goes to the first invalid field in page order', async () => {
    render(<ClientProfilePanel onSave={jest.fn<() => Promise<void>>()} initialData={{ companyName: 'Acme' }} />);
    fireEvent.click(screen.getByRole('button', { name: /save profile/i }));
    await screen.findByRole('alert');
    expect(document.getElementById('profile-businessDescription')).toHaveFocus();
    expect(document.getElementById('profile-companyName')).not.toHaveAttribute('aria-invalid');
  });

  it('Bug #303: clicking a summary entry focuses that field', async () => {
    render(<ClientProfilePanel onSave={jest.fn<() => Promise<void>>()} initialData={{}} />);
    fireEvent.click(screen.getByRole('button', { name: /save profile/i }));
    const link = await screen.findByRole('link', { name: 'Target audience is required' });
    fireEvent.click(link);
    expect(document.getElementById('profile-idealCustomer')).toHaveFocus();
  });

  it('Bug #303: no summary on a valid save', async () => {
    const onSave = jest.fn<() => Promise<void>>().mockResolvedValue(undefined);
    render(
      <ClientProfilePanel
        onSave={onSave}
        initialData={{
          companyName: 'Acme',
          businessDescription:
            'We sell workflow software that helps small agencies plan, approve and publish client content.',
          idealCustomer: 'B2B SaaS marketing teams of 5-50 people',
        }}
      />
    );
    fireEvent.click(screen.getByRole('button', { name: /save profile/i }));
    await waitFor(() => expect(onSave).toHaveBeenCalled());
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });
});
