/**
 * Smoke tests for TemplateQuantitySelector component, plus MEDIA-WIZARD-02's image posts.
 */
import { describe, it, expect, jest, beforeEach } from '@jest/globals';
import { render, screen, fireEvent } from '@testing-library/react';
import { TemplateQuantitySelector } from '../TemplateQuantitySelector';
import { mediaApi } from '@/api/media';
import { renderWithProviders } from '@/test-utils';

jest.mock('@/api/media', () => ({
  mediaApi: { pipelines: jest.fn() },
}));

const pipelines = mediaApi.pipelines as unknown as jest.Mock<() => Promise<unknown>>;

function renderSelector(props: Record<string, unknown> = {}) {
  const { wrapper } = renderWithProviders();
  return render(<TemplateQuantitySelector {...(props as object)} />, { wrapper });
}

beforeEach(() => {
  pipelines.mockReset();
  pipelines.mockResolvedValue({
    pipelines: {},
    image_credits: 10,
    availability: { gen_image: { available: true, reason: null } },
  });
});

describe('TemplateQuantitySelector Component', () => {
  const mockOnChange = jest.fn();

  it('should render without crashing', () => {
    const { container } = renderSelector({ templateId: 1, quantity: 5, onChange: mockOnChange });
    expect(container).toBeInTheDocument();
  });

  it('should render quantity controls', () => {
    const { container } = renderSelector({ templateId: 1, quantity: 5, onChange: mockOnChange });
    // Should have buttons or input for quantity
    const inputs = container.querySelectorAll('button, input');
    expect(inputs.length).toBeGreaterThan(0);
  });

  it('should display current quantity', () => {
    const { container } = renderSelector({ templateId: 1, quantity: 10, onChange: mockOnChange });
    expect(container).toHaveTextContent('10');
  });
});

describe('TemplateQuantitySelector accessible names (#358)', () => {
  it('names every template quantity input after its template', async () => {
    renderSelector({ onContinue: jest.fn() });
    const imagePosts = await screen.findByRole('spinbutton', { name: /image posts/i });
    const quantities = screen.getAllByRole('spinbutton').filter((el) => el !== imagePosts);
    // The web-qa audit found 15 unnamed quantity inputs, one per template.
    expect(quantities).toHaveLength(15);
    for (const input of quantities) {
      expect(input).toHaveAccessibleName(/^Quantity for \d+\. \S/);
    }
  });

  it('labels the Custom Topics textarea', async () => {
    renderSelector({ onContinue: jest.fn() });
    expect(
      await screen.findByRole('textbox', { name: /custom topics \(optional\)/i }),
    ).toBeInTheDocument();
  });
});

describe('TemplateQuantitySelector image posts (MEDIA-WIZARD-02)', () => {
  it('cannot continue with no posts of either kind', async () => {
    renderSelector({ onContinue: jest.fn() });
    await screen.findByRole('spinbutton', { name: /image posts/i });
    expect(screen.getByRole('button', { name: /continue to generation/i })).toBeDisabled();
  });

  it('continues with image posts only, passing the choice and the caption credits', async () => {
    const onContinue = jest.fn();
    renderSelector({ onContinue });
    fireEvent.change(await screen.findByRole('spinbutton', { name: /image posts/i }), {
      target: { value: '2' },
    });
    expect(screen.getByText(/2 image posts, no text posts/i)).toBeInTheDocument();
    const button = screen.getByRole('button', { name: /continue to generation/i });
    expect(button).toHaveTextContent('(10 credits)');
    fireEvent.click(button);
    expect(onContinue).toHaveBeenCalledWith({}, false, 10, [], 'generic', { count: 2, captions: true });
  });

  it('charges nothing now for image posts without AI captions', async () => {
    const onContinue = jest.fn();
    renderSelector({ onContinue, initialImagePosts: { count: 3, captions: false } });
    const button = await screen.findByRole('button', { name: /continue to generation/i });
    expect(button).toHaveTextContent('(0 credits)');
    fireEvent.click(button);
    expect(onContinue).toHaveBeenCalledWith({}, false, 0, [], 'generic', { count: 3, captions: false });
  });
});
