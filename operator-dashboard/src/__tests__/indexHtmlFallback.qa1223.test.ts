/**
 * QA-1223 NEW-BLANK-ON-ASSET-FAIL: when a JS bundle fails to load every public page
 * rendered blank. index.html now ships a static message that React replaces on mount.
 */
import { describe, it, expect, jest } from '@jest/globals';
import fs from 'node:fs';
import path from 'node:path';

const html = fs.readFileSync(path.resolve(__dirname, '../../index.html'), 'utf8');

/** Loads index.html into the jsdom document, running its inline scripts. */
function loadIndex(): void {
  const doc = new DOMParser().parseFromString(html, 'text/html');
  document.body.innerHTML = doc.body.innerHTML.replace(/<script[\s\S]*?<\/script>/g, '');
  doc.querySelectorAll('script:not([src])').forEach((s) => {
    new Function(s.textContent ?? '')();
  });
}

describe('index.html boot fallback', () => {
  it('has static content inside #root so a failed bundle is never a blank page', () => {
    const root = new DOMParser().parseFromString(html, 'text/html').getElementById('root');
    expect(root?.textContent?.trim().length ?? 0).toBeGreaterThan(0);
  });

  it('shows a reload message when a script or preload link fails to load', () => {
    loadIndex();
    const error = document.getElementById('boot-fallback-error') as HTMLElement;
    expect(error.hidden).toBe(true);
    const script = document.createElement('script');
    document.body.appendChild(script);
    script.dispatchEvent(new Event('error'));
    expect(error.hidden).toBe(false);
    expect(error.textContent).toMatch(/couldn.t load/i);
    expect(error.querySelector('button')?.textContent).toMatch(/reload/i);
  });

  it('keeps the current URL on reload so a ?next= redirect target survives', () => {
    expect(html).toMatch(/location\.reload\(\)/);
    expect(html).not.toMatch(/location\.(href|assign|replace)\s*=/);
  });
});

describe('index.html boot fallback with a slow bundle', () => {
  it('rewords the loading line after 15s but never shows the failure/reload prompt', () => {
    jest.useFakeTimers();
    try {
      loadIndex();
      jest.advanceTimersByTime(16000);
      expect(document.getElementById('boot-fallback-loading')?.textContent).toMatch(/still loading/i);
      expect((document.getElementById('boot-fallback-error') as HTMLElement).hidden).toBe(true);
    } finally {
      jest.useRealTimers();
    }
  });
});
