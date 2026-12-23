import { describe, it, expect } from '@jest/globals';
import { screen } from '@testing-library/react';
import { renderWithRouter } from '@/__tests__/setup/test-utils';
import NotFound from '../NotFound';

describe('NotFound page', () => {
  it('renders a 404 heading and a link home', () => {
    renderWithRouter(<NotFound />);
    expect(screen.getByRole('heading', { name: /page not found/i })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /home|dashboard/i })).toHaveAttribute('href', '/');
  });
});
