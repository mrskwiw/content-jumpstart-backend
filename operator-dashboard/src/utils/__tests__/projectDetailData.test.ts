import {
  buildActivity,
  buildTimeline,
  latestQaScore,
  projectPlatforms,
  summarizePostQuality,
} from '../projectDetailData';
import type { Deliverable, PostDraft, Run } from '@/types/domain';

const run = (over: Partial<Run>): Run =>
  ({ id: 'run-x', projectId: 'p1', isBatch: false, startedAt: '2026-12-01T00:00:00Z', ...over }) as Run;

const post = (over: Partial<PostDraft>): PostDraft =>
  ({ id: 'post-x', projectId: 'p1', runId: 'r1', content: 'c', createdAt: '2026-12-01T00:00:00Z', ...over }) as PostDraft;

const deliverable = (over: Partial<Deliverable>): Deliverable =>
  ({
    id: 'del-x',
    projectId: 'p1',
    clientId: 'c1',
    format: 'txt',
    path: 'x.txt',
    status: 'ready',
    createdAt: '2026-12-03T00:00:00Z',
    ...over,
  }) as Deliverable;

describe('latestQaScore (BUGS #276: was a hardcoded 87)', () => {
  it('is null when no run has been scored', () => {
    expect(latestQaScore([run({ qaScore: null })])).toBeNull();
    expect(latestQaScore([])).toBeNull();
  });

  it('uses the most recent scored run, as a percentage', () => {
    expect(
      latestQaScore([
        run({ id: 'old', startedAt: '2026-11-01T00:00:00Z', qaScore: 0.5 }),
        run({ id: 'new', startedAt: '2026-12-01T00:00:00Z', qaScore: 0.734 }),
        run({ id: 'newest-unscored', startedAt: '2026-12-02T00:00:00Z', qaScore: null }),
      ])
    ).toBe(73);
  });
});

describe('summarizePostQuality', () => {
  it('counts flagged, missing-CTA and placeholder posts from saved flags', () => {
    const s = summarizePostQuality([
      post({ status: 'approved', wordCount: 100 }),
      post({ status: 'flagged', hasCta: false, flags: ['no_cta'], wordCount: 200 }),
      post({ status: 'flagged', hasCta: true, flags: ['placeholder'] }),
    ]);
    expect(s).toEqual({
      total: 3,
      flagged: 2,
      missingCta: 2, // the approved post has no hasCta, so it counts as not having one
      ctaPercentage: (1 / 3) * 100,
      placeholders: 1,
      averageWords: 150,
    });
  });

  // BUGS #302: the deliverable Quality tab shows 62.5% of posts with a CTA
  // (calculate_qa_summary: 5 of 8 posts have has_cta). The project's Quality Report must
  // report the matching 3 missing, not 0 from an unrelated flag.
  it('agrees with the deliverable Quality tab on the same 8-post fixture', () => {
    const posts = [
      ...Array.from({ length: 5 }, () => post({ hasCta: true })),
      ...Array.from({ length: 3 }, () => post({ hasCta: false })), // no `no_cta` flag saved
    ];
    const s = summarizePostQuality(posts);
    expect(s.missingCta).toBe(3);
    expect(s.ctaPercentage).toBe(62.5);
  });

  it('has no CTA percentage without posts', () => {
    expect(summarizePostQuality([]).ctaPercentage).toBeNull();
  });

  it('has no average when no post has a word count', () => {
    expect(summarizePostQuality([]).averageWords).toBeNull();
  });
});

describe('buildTimeline', () => {
  it('uses real run and delivery timestamps, null when absent', () => {
    const t = buildTimeline(
      { createdAt: '2026-11-30T00:00:00Z' },
      [
        run({ startedAt: '2026-12-02T00:00:00Z', status: 'succeeded', completedAt: '2026-12-02T01:00:00Z' }),
        run({ startedAt: '2026-12-01T00:00:00Z', status: 'failed', completedAt: '2026-12-01T01:00:00Z' }),
      ],
      [deliverable({})]
    );
    expect(t).toEqual({
      created: '2026-11-30T00:00:00Z',
      firstRun: '2026-12-01T00:00:00Z',
      lastCompletedRun: '2026-12-02T01:00:00Z',
      delivered: null,
    });
  });
});

describe('buildTimeline last successful run (BUGS #302)', () => {
  it('counts a succeeded run that has no completedAt, by its start time', () => {
    const t = buildTimeline(
      { createdAt: '2026-11-30T00:00:00Z' },
      [
        run({ startedAt: '2026-12-01T00:00:00Z', status: 'succeeded', completedAt: null }),
        run({ startedAt: '2026-12-03T00:00:00Z', status: 'failed' }),
      ],
      []
    );
    expect(t.lastCompletedRun).toBe('2026-12-01T00:00:00Z');
  });

  it('is null when no run succeeded', () => {
    expect(buildTimeline({ createdAt: null }, [run({ status: 'failed' })], []).lastCompletedRun).toBeNull();
  });
});

describe('projectPlatforms (was a fixed "LinkedIn, Microblog")', () => {
  it('merges project and post platforms without duplicates', () => {
    expect(
      projectPlatforms({ platforms: ['LinkedIn'], targetPlatform: 'linkedin' }, [
        post({ targetPlatform: 'blog' }),
        post({ targetPlatform: 'linkedin' }),
      ])
    ).toEqual(['linkedin', 'blog']);
  });

  it('is empty when nothing is known', () => {
    expect(projectPlatforms({ platforms: [], targetPlatform: null }, [])).toEqual([]);
  });
});

describe('buildActivity (was a fabricated log)', () => {
  it('lists real events newest first', () => {
    const events = buildActivity(
      { id: 'p1', createdAt: '2026-11-30T00:00:00Z' },
      [run({ id: 'r1', status: 'failed', completedAt: '2026-12-01T00:00:00Z', errorMessage: 'boom' })],
      [deliverable({ id: 'd1', createdAt: '2026-12-03T00:00:00Z' })]
    );
    expect(events.map((e) => e.action)).toEqual([
      'Deliverable created',
      'Generation run failed',
      'Project created',
    ]);
    expect(events[1].details).toBe('boom');
  });
});
