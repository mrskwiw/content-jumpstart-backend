import type { ReactNode } from 'react';
import { humanizeEnum } from '@/utils/researchFormat';

interface StructuredDataProps {
  /** Arbitrary parsed research output (object, array or scalar). */
  value: unknown;
}

/** Renders a scalar leaf as text. */
function renderLeaf(value: unknown): ReactNode {
  if (value === null || value === undefined || value === '') return <span className="text-gray-400">—</span>;
  if (typeof value === 'boolean') return value ? 'Yes' : 'No';
  return String(value);
}

/**
 * Renders arbitrary JSON as a readable nested list (labelled keys, bullet arrays)
 * instead of a raw JSON dump. Used when the formatted report file is unavailable.
 */
export function StructuredData({ value }: StructuredDataProps) {
  if (Array.isArray(value)) {
    if (value.length === 0) return <span className="text-gray-400">—</span>;
    return (
      <ul className="list-disc space-y-1 pl-5">
        {value.map((item, i) => (
          <li key={i}>
            <StructuredData value={item} />
          </li>
        ))}
      </ul>
    );
  }
  if (value !== null && typeof value === 'object') {
    const entries = Object.entries(value as Record<string, unknown>);
    if (entries.length === 0) return <span className="text-gray-400">—</span>;
    return (
      <dl className="space-y-3">
        {entries.map(([key, val]) => (
          <div key={key}>
            <dt className="text-xs font-semibold uppercase tracking-wide text-gray-500 dark:text-gray-400">
              {humanizeEnum(key)}
            </dt>
            <dd className="mt-1 pl-0 text-sm text-gray-800 dark:text-gray-100">
              <StructuredData value={val} />
            </dd>
          </div>
        ))}
      </dl>
    );
  }
  return <span>{renderLeaf(value)}</span>;
}
