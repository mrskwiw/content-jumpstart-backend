import { describe, expect, it } from '@jest/globals';
import { render, screen } from '@testing-library/react';
import { StructuredData } from '../StructuredData';

describe('StructuredData labels', () => {
  it('humanises snake_case and camelCase keys without mangling words', () => {
    render(<StructuredData value={{ competitive_analysis: 'x', marketShare: '40%', seoScore: '7' }} />);
    expect(screen.getByText('Competitive Analysis')).toBeInTheDocument();
    expect(screen.getByText('Market share')).toBeInTheDocument();
    expect(screen.getByText('SEO score')).toBeInTheDocument();
  });
});
