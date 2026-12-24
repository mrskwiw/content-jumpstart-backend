import { useState, useMemo, useCallback, type ComponentType } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import {
  Calendar as CalendarIcon,
  ChevronLeft,
  ChevronRight,
  Clock,
  FileText,
  Download,
  Plus,
  Users,
  Filter,
  X,
  AlertTriangle,
  ImageIcon,
} from 'lucide-react';
import { AddVisualDialog } from '@/components/calendar/AddVisualDialog';
import { addVisualEligibility } from '@/utils/addVisualEligibility';
import { distributionApi, type ScheduledPost } from '@/api/distribution';
import { deliverablesApi } from '@/api/deliverables';
import { clientsApi } from '@/api/clients';
import { projectsApi } from '@/api/projects';
import type { Deliverable } from '@/types/domain';
import { downloadIcs } from '@/utils/ics';
import { toast } from 'sonner';
import { QueryErrorState } from '@/components/ui/QueryErrorState';
import { formatDate, formatDateTime, formatTime } from '@/utils/preferences';
import {
  format,
  startOfMonth,
  endOfMonth,
  startOfWeek,
  endOfWeek,
  eachDayOfInterval,
  isSameMonth,
  isSameDay,
  isToday,
  addMonths,
  subMonths,
  addWeeks,
  subWeeks,
  parseISO,
  startOfDay,
} from 'date-fns';

const UPCOMING_LIMIT = 5;

type ViewMode = 'month' | 'week' | 'list';

type EventType = 'post' | 'deadline' | 'team';

interface CalendarEvent {
  id: string;
  title: string;
  date: string; // ISO date string
  type: EventType;
  client?: string;
  project?: string;
  description?: string;
  /** Platform label (e.g. "Linkedin"), shown beside the content title. */
  platform?: string;
  status?: string;
  // Server-computed (Decision #220): whether the worker will still act on this post. A failed
  // post with isActive=false has exhausted its retries — distinguishes "retrying" from "gave up".
  isActive?: boolean;
  /** The underlying queue row (post events only), for "Add visual". */
  scheduledPost?: ScheduledPost;
}

// Only *truly terminal* states are dropped: a posted or canceled job is done and must
// not masquerade as an actionable future post. `failed` is deliberately NOT terminal —
// the distribution orchestrator re-queues failed posts (up to 24h / 3 attempts), so a
// failed row is still actionable and stays on the calendar, flagged distinctly (see
// statusBadge) rather than silently vanishing. Excluding by known-terminal state (not
// include-only-known-active) means any new pending-like status still surfaces.
// A draft is not scheduled to publish at all (BUGS #309), so it is hidden here too; the Queue lists it.
const TERMINAL_POST_STATUSES = new Set(['posted', 'canceled', 'cancelled', 'draft']);

// A short, distinct label for a non-routine post status so failed/in-flight rows don't
// look like ordinary healthy upcoming posts. `pending` is the normal case → no badge.
// A failed post is split by the server-computed isActive: still-retrying vs retries-exhausted
// ("gave up"), so an exhausted row reads as terminal rather than falsely "retrying" forever.
function statusBadge(status?: string, isActive?: boolean): { label: string; cls: string } | null {
  switch ((status ?? '').toLowerCase()) {
    case 'failed':
      return isActive === false
        ? {
            label: 'Failed — gave up',
            cls: 'bg-red-200 text-red-900 dark:bg-red-950/50 dark:text-red-200',
          }
        : {
            label: 'Failed — retrying',
            cls: 'bg-red-100 text-red-700 dark:bg-red-900/30 dark:text-red-300',
          };
    case 'posting':
      return {
        label: 'Posting',
        cls: 'bg-amber-100 text-amber-700 dark:bg-amber-900/30 dark:text-amber-300',
      };
    default:
      return null;
  }
}

// A failed post whose retries are exhausted (isActive===false) is historical, not live work:
// it still shows on the grid (badged "gave up") but must NOT count as upcoming/actionable
// (Decision #220) — otherwise operators are told there's work left after the worker gave up.
function isActionablePost(event: CalendarEvent): boolean {
  return !(
    event.type === 'post' &&
    (event.status ?? '').toLowerCase() === 'failed' &&
    event.isActive === false
  );
}

/** Max characters of post content shown as an event title. */
const TITLE_MAX = 60;

/** Truncates post content for use as a title, adding an ellipsis when cut. */
function excerptOf(content: string | null | undefined): string {
  const text = (content ?? '').replace(/\s+/g, ' ').trim();
  return text.length > TITLE_MAX ? `${text.slice(0, TITLE_MAX - 1).trimEnd()}…` : text;
}

/** Map a scheduled distribution post onto a calendar 'post' event. The title is the (truncated)
 *  post content so rows are identifiable; the platform is a separate label. The queue schema
 *  exposes no client/project names, so those are left unset (optional). */
function scheduledPostToEvent(sp: ScheduledPost): CalendarEvent {
  const platform = sp.platform ? sp.platform[0].toUpperCase() + sp.platform.slice(1) : 'Post';
  return {
    id: sp.id,
    title: excerptOf(sp.content) || `${platform} post`,
    platform,
    date: sp.scheduled_for,
    type: 'post',
    status: sp.status,
    isActive: sp.is_active,
    scheduledPost: sp,
  };
}

const VIEW_MODES: ViewMode[] = ['month', 'week', 'list'];
const EVENT_TYPES: EventType[] = ['post', 'deadline', 'team'];

/**
 * Map a ready-to-send deliverable onto a calendar "ready to deliver" event. Deliverables
 * carry no due date of their own, so the entry sits on today and is shown as a date only;
 * it is not a deadline and is never overdue. The title names the client and project (or,
 * when those are unknown, the deliverable) so the entries are distinguishable.
 */
function deliverableToDeadline(
  d: Deliverable,
  today: Date,
  clientName?: string,
  projectName?: string,
): CalendarEvent {
  const who = [clientName, projectName].filter(Boolean).join(' — ');
  const what = `${d.format.toUpperCase()} deliverable`;
  return {
    id: `deliverable-${d.id}`,
    title: who ? `${who}: ready to deliver (${what})` : `Ready to deliver (${what})`,
    date: today.toISOString(),
    type: 'deadline',
    status: d.status,
    client: clientName,
    project: projectName,
  };
}

/** Date-only for "ready to deliver" entries (they have no time of day); date and time otherwise. */
function formatEventWhen(event: CalendarEvent): string {
  return event.type === 'deadline' ? formatDate(event.date) : formatDateTime(event.date);
}

/**
 * One calendar event row (icon, title, status badge, client/description, the "Image" badge and
 * the "Add visual" button, date/time). Shared by the List view and the Month view's
 * selected-day panel so the Add visual behaviour (disabled-with-reason) lives in one place.
 */
function EventRow({
  event,
  Icon,
  onAddVisual,
}: {
  event: CalendarEvent;
  Icon: ComponentType<{ className?: string }>;
  onAddVisual: (sp: ScheduledPost) => void;
}) {
  return (
      <div key={event.id} className="p-4 hover:bg-neutral-50 dark:hover:bg-neutral-800">
        <div className="flex items-start justify-between">
          <div className="flex items-start gap-3">
            <div className={`rounded-lg p-2 ${
              event.type === 'post' ? 'bg-primary-100 dark:bg-primary-900/20' :
              event.type === 'deadline' ? 'bg-red-100 dark:bg-red-900/20' :
              'bg-emerald-100 dark:bg-emerald-900/20'
            }`}>
              <Icon className={`h-4 w-4 ${
                event.type === 'post' ? 'text-primary-600 dark:text-primary-400' :
                event.type === 'deadline' ? 'text-red-600 dark:text-red-400' :
                'text-emerald-600 dark:text-emerald-400'
              }`} />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h4 className="font-medium text-neutral-900 dark:text-neutral-100">{event.title}</h4>
                {event.platform && (
                  <span className="rounded bg-neutral-100 px-1.5 py-0.5 text-xs text-neutral-600 dark:bg-neutral-800 dark:text-neutral-300">
                    {event.platform}
                  </span>
                )}
                {(() => {
                  const b = statusBadge(event.status, event.isActive);
                  return b ? (
                    <span className={`rounded-full px-2 py-0.5 text-xs font-medium ${b.cls}`}>
                      {b.label}
                    </span>
                  ) : null;
                })()}
              </div>
              {event.client && (
                <p className="text-sm text-neutral-600 dark:text-neutral-400 mt-1">
                  Client: {event.client} • Project: {event.project}
                </p>
              )}
              {event.scheduledPost && (() => {
                const sp = event.scheduledPost;
                const el = addVisualEligibility(sp, new Date());
                return (
                  <div className="mt-2 flex items-center gap-2">
                    {sp.has_media && (
                      <span
                        aria-label="Has image"
                        className="inline-flex items-center gap-1 rounded bg-primary-100 px-1.5 py-0.5 text-xs text-primary-700 dark:bg-primary-900/30 dark:text-primary-300"
                      >
                        <ImageIcon className="h-3 w-3" />
                        Image
                      </span>
                    )}
                    {el.show && (
                      <button
                        type="button"
                        disabled={!el.enabled}
                        title={el.reason}
                        onClick={() => onAddVisual(sp)}
                        className="inline-flex items-center gap-1 text-xs text-primary-600 hover:text-primary-700 disabled:cursor-not-allowed disabled:text-neutral-400 dark:text-primary-400 dark:hover:text-primary-300 dark:disabled:text-neutral-600"
                      >
                        <ImageIcon className="h-3 w-3" />
                        Add visual
                      </button>
                    )}
                  </div>
                );
              })()}
            </div>
          </div>
          <div className="text-right">
            <p className="text-sm font-medium text-neutral-900 dark:text-neutral-100">
              {formatEventWhen(event)}
            </p>
          </div>
        </div>
      </div>
  );
}

export default function Calendar() {
  // View, browsed date and type filters live in the URL so reload, back and shared links keep them.
  const [searchParams, setSearchParams] = useSearchParams();
  const [todayAtLoad] = useState(() => new Date());
  const viewParam = searchParams.get('view') as ViewMode | null;
  const viewMode: ViewMode = viewParam && VIEW_MODES.includes(viewParam) ? viewParam : 'month';
  const dateParam = searchParams.get('date');
  const currentDate = useMemo(() => {
    const parsed = dateParam && /^\d{4}-\d{2}-\d{2}$/.test(dateParam) ? parseISO(dateParam) : null;
    return parsed && !Number.isNaN(parsed.getTime()) ? parsed : todayAtLoad;
  }, [dateParam, todayAtLoad]);
  const typesParam = searchParams.get('types');
  const selectedEventTypes = useMemo<EventType[]>(
    () =>
      typesParam === null
        ? EVENT_TYPES
        : EVENT_TYPES.filter((t) => typesParam.split(',').includes(t)),
    [typesParam],
  );
  const updateParams = useCallback(
    (changes: Record<string, string | null>) => {
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          for (const [key, value] of Object.entries(changes)) {
            if (value === null) next.delete(key);
            else next.set(key, value);
          }
          return next;
        },
        { replace: true },
      );
    },
    [setSearchParams],
  );
  const setCurrentDate = (date: Date) => updateParams({ date: format(date, 'yyyy-MM-dd') });
  const setViewMode = (mode: ViewMode) => updateParams({ view: mode === 'month' ? null : mode });
  const [selectedDate, setSelectedDate] = useState<Date | null>(null);
  const [visualFor, setVisualFor] = useState<ScheduledPost | null>(null);

  // Real posting schedule from the distribution queue. Ready-to-deliver/team events have no
  // backend source yet, so only 'post' events are populated (the filter chips remain).
  const {
    data: scheduledPosts = [],
    isLoading,
    isError,
    error: scheduleError,
    isFetching: scheduleFetching,
    refetch: refetchSchedule,
  } = useQuery({
    queryKey: ['distribution', 'queue'],
    queryFn: () => distributionApi.queue(),
  });

  // Ready to deliver: deliverables ready to send, the same list the Dashboard counts as
  // "Deliveries Due Today". A failed load just leaves the deadlines out.
  const { data: deliverables = [] } = useQuery({
    queryKey: ['deliverables'],
    queryFn: () => deliverablesApi.list({}),
  });

  // Names for the ready-to-deliver titles; a failed lookup just leaves the names out.
  const { data: clients = [] } = useQuery({ queryKey: ['clients'], queryFn: () => clientsApi.list() });
  const { data: projectsPage } = useQuery({
    queryKey: ['projects', 'calendar-names'],
    queryFn: () => projectsApi.list({ page_size: 100 }),
  });

  const events = useMemo(() => {
    const posts = scheduledPosts
      .filter((sp) => !TERMINAL_POST_STATUSES.has((sp.status ?? '').toLowerCase()))
      .map(scheduledPostToEvent);
    const today = startOfDay(new Date());
    const clientNames = new Map(clients.map((c) => [c.id, c.name]));
    const projectNames = new Map((projectsPage?.items ?? []).map((p) => [p.id, p.name]));
    const deadlines = deliverables
      .filter((d) => d.status === 'ready')
      .map((d) => deliverableToDeadline(d, today, clientNames.get(d.clientId), projectNames.get(d.projectId)));
    return [...posts, ...deadlines];
  }, [scheduledPosts, deliverables, clients, projectsPage]);

  // No source produces team events yet, so the Team filter and counter stay hidden until one exists.
  const hasTeamEvents = events.some((e) => e.type === 'team');

  // Filter events by selected types
  const filteredEvents = useMemo(() => {
    return events.filter(event => selectedEventTypes.includes(event.type));
  }, [events, selectedEventTypes]);

  // Get calendar days for current month view
  const calendarDays = useMemo(() => {
    const start = startOfWeek(startOfMonth(currentDate));
    const end = endOfWeek(endOfMonth(currentDate));
    return eachDayOfInterval({ start, end });
  }, [currentDate]);

  // Get events for a specific date
  const getEventsForDate = (date: Date) => {
    return filteredEvents.filter(event =>
      isSameDay(parseISO(event.date), date)
    );
  };

  // Upcoming = the next few not-yet-due events from the SAME filtered set the List View shows
  // (no 7-day cut-off, which left the sidebar empty while the list had upcoming posts).
  const upcomingEvents = useMemo(() => {
    const now = new Date().getTime();
    return filteredEvents
      .filter(isActionablePost) // exhausted failures are historical, not upcoming work
      .filter(event => parseISO(event.date).getTime() >= now)
      .sort((a, b) => parseISO(a.date).getTime() - parseISO(b.date).getTime())
      .slice(0, UPCOMING_LIMIT);
  }, [filteredEvents]);

  // "This Week" counts actionable posts in the real current week, independent of the view or the
  // month being browsed, so it can't change when switching views.
  const thisWeekPostCount = useMemo(() => {
    const today = new Date();
    const start = startOfWeek(today);
    const end = endOfWeek(today);
    return filteredEvents.filter(e => {
      if (e.type !== 'post' || !isActionablePost(e)) return false;
      const d = parseISO(e.date);
      return d >= start && d <= end;
    }).length;
  }, [filteredEvents]);

  const weekDays = useMemo(
    () => eachDayOfInterval({ start: startOfWeek(currentDate), end: endOfWeek(currentDate) }),
    [currentDate]
  );

  const sortedEvents = useMemo(
    () => [...filteredEvents].sort((a, b) => parseISO(a.date).getTime() - parseISO(b.date).getTime()),
    [filteredEvents]
  );

  /** Export every visible (non-terminal, filter-matching) post as an .ics file. */
  const exportIcs = () => {
    if (filteredEvents.length === 0) {
      toast.info('There are no scheduled posts to export.');
      return;
    }
    downloadIcs(
      filteredEvents.map(e => ({
        uid: e.id,
        title: `${e.platform ?? 'Post'}: ${e.title}`,
        start: e.date,
        description: e.scheduledPost?.content ?? undefined,
      }))
    );
    const n = filteredEvents.length;
    toast.success(`Exported ${n} post${n === 1 ? '' : 's'} to content-calendar.ics`);
  };

  // Exhausted failures ("gave up") — kept OUT of the actionable count but surfaced as their
  // own bucket so an abandoned publish state stays visible for cleanup (Decision #220) rather
  // than making the dashboard look clean/empty when retries are actually done. Deliberately
  // computed from the UNFILTERED events (not filteredEvents) so this cleanup signal doesn't
  // vanish when the operator toggles the 'post' event-type filter off.
  const abandonedCount = useMemo(
    () => events.filter(e => e.type === 'post' && !isActionablePost(e)).length,
    [events]
  );

  // Toggle event type filter
  const toggleEventType = (type: EventType) => {
    const next = selectedEventTypes.includes(type)
      ? selectedEventTypes.filter(t => t !== type)
      : [...selectedEventTypes, type];
    updateParams({ types: next.length === EVENT_TYPES.length ? null : next.join(',') });
  };

  // Navigate months
  const unit = viewMode === 'week' ? 'week' : 'month';
  const goToPrevious = () =>
    setCurrentDate(viewMode === 'week' ? subWeeks(currentDate, 1) : subMonths(currentDate, 1));
  const goToNext = () =>
    setCurrentDate(viewMode === 'week' ? addWeeks(currentDate, 1) : addMonths(currentDate, 1));
  const goToToday = () => updateParams({ date: null });

  // Get event type badge color
  const getEventTypeBadge = (type: EventType) => {
    switch (type) {
      case 'post':
        return 'bg-primary-100 dark:bg-primary-900/20 text-primary-700 dark:text-primary-300 border-primary-200 dark:border-primary-700';
      case 'deadline':
        return 'bg-red-100 dark:bg-red-900/20 text-red-700 dark:text-red-300 border-red-200 dark:border-red-700';
      case 'team':
        return 'bg-emerald-100 dark:bg-emerald-900/20 text-emerald-700 dark:text-emerald-300 border-emerald-200 dark:border-emerald-700';
    }
  };

  const getEventTypeIcon = (type: EventType) => {
    switch (type) {
      case 'post':
        return FileText;
      case 'deadline':
        return Clock;
      case 'team':
        return Users;
    }
  };

  return (
    <div className="space-y-6">
      {/* Header */}
      <header className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-semibold text-neutral-900 dark:text-neutral-100">Calendar</h1>
          <p className="text-sm text-neutral-600 dark:text-neutral-400">
            Posting schedules and deliverables ready to send
          </p>
          {isLoading && (
            <p className="mt-1 text-xs text-neutral-400 dark:text-neutral-500">Loading schedule…</p>
          )}
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            disabled
            title="Custom events are not available yet. Scheduled posts appear here automatically."
            className="inline-flex items-center gap-2 rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 px-4 py-2 text-sm font-medium text-neutral-400 dark:text-neutral-600 cursor-not-allowed"
          >
            <Plus className="h-4 w-4" />
            Add Event (coming soon)
          </button>
          <button
            type="button"
            onClick={exportIcs}
            disabled={isError}
            title={isError ? "The schedule didn't load, so there is nothing to export" : undefined}
            className="disabled:cursor-not-allowed disabled:opacity-50 inline-flex items-center gap-2 rounded-lg bg-primary-600 dark:bg-primary-500 px-4 py-2 text-sm font-medium text-white hover:bg-primary-700 dark:hover:bg-primary-600">
            <Download className="h-4 w-4" />
            Export ICS
          </button>
        </div>
      </header>

      {isError && (
        <QueryErrorState
          title="Couldn't load the posting schedule."
          error={scheduleError}
          onRetry={() => void refetchSchedule()}
          retrying={scheduleFetching}
        />
      )}

      {/* Filters */}
      <div className="flex items-center gap-4 rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-4">
        <div className="flex items-center gap-2">
          <Filter className="h-4 w-4 text-neutral-400 dark:text-neutral-500" />
          <span className="text-sm font-medium text-neutral-700 dark:text-neutral-300">Filter by:</span>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            aria-pressed={selectedEventTypes.includes('post')}
            onClick={() => toggleEventType('post')}
            className={`inline-flex items-center gap-2 rounded-lg border px-3 py-1.5 text-sm font-medium transition-colors ${
              selectedEventTypes.includes('post')
                ? 'border-primary-600 dark:border-primary-500 bg-primary-50 dark:bg-primary-900/20 text-primary-700 dark:text-primary-300'
                : 'border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 text-neutral-700 dark:text-neutral-300 hover:bg-neutral-50 dark:hover:bg-neutral-800'
            }`}
          >
            <FileText className="h-3 w-3" />
            Posts
            {!selectedEventTypes.includes('post') && <X className="h-3 w-3" />}
          </button>
          <button
            type="button"
            aria-pressed={selectedEventTypes.includes('deadline')}
            onClick={() => toggleEventType('deadline')}
            className={`inline-flex items-center gap-2 rounded-lg border px-3 py-1.5 text-sm font-medium transition-colors ${
              selectedEventTypes.includes('deadline')
                ? 'border-red-600 dark:border-red-500 bg-red-50 dark:bg-red-900/20 text-red-700 dark:text-red-300'
                : 'border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 text-neutral-700 dark:text-neutral-300 hover:bg-neutral-50 dark:hover:bg-neutral-800'
            }`}
          >
            <Clock className="h-3 w-3" />
            Ready to deliver
            {!selectedEventTypes.includes('deadline') && <X className="h-3 w-3" />}
          </button>
          {hasTeamEvents && (
          <button
            type="button"
            aria-pressed={selectedEventTypes.includes('team')}
            onClick={() => toggleEventType('team')}
            className={`inline-flex items-center gap-2 rounded-lg border px-3 py-1.5 text-sm font-medium transition-colors ${
              selectedEventTypes.includes('team')
                ? 'border-emerald-600 dark:border-emerald-500 bg-emerald-50 dark:bg-emerald-900/20 text-emerald-700 dark:text-emerald-300'
                : 'border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 text-neutral-700 dark:text-neutral-300 hover:bg-neutral-50 dark:hover:bg-neutral-800'
            }`}
          >
            <Users className="h-3 w-3" />
            Team
            {!selectedEventTypes.includes('team') && <X className="h-3 w-3" />}
          </button>
          )}
        </div>
      </div>

      <div className="grid gap-6 lg:grid-cols-[1fr_320px]">
        {/* Main Calendar */}
        <div className="space-y-4">
          {/* Calendar Navigation */}
          <div className="flex items-center justify-between rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-4">
            <div className="flex items-center gap-2">
              <button
                onClick={goToPrevious}
                aria-label={`Previous ${unit}`}
                className="inline-flex items-center justify-center rounded-lg border border-neutral-200 dark:border-neutral-700 p-2 text-neutral-700 dark:text-neutral-300 hover:bg-neutral-50 dark:hover:bg-neutral-800"
              >
                <ChevronLeft className="h-4 w-4" />
              </button>
              <button
                onClick={goToNext}
                aria-label={`Next ${unit}`}
                className="inline-flex items-center justify-center rounded-lg border border-neutral-200 dark:border-neutral-700 p-2 text-neutral-700 dark:text-neutral-300 hover:bg-neutral-50 dark:hover:bg-neutral-800"
              >
                <ChevronRight className="h-4 w-4" />
              </button>
            </div>
            <h2 className="text-lg font-semibold text-neutral-900 dark:text-neutral-100">
              {viewMode === 'week'
                ? `${format(weekDays[0], 'MMM d')} – ${format(weekDays[6], 'MMM d, yyyy')}`
                : format(currentDate, 'MMMM yyyy')}
            </h2>
            <button
              onClick={goToToday}
              className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 px-4 py-2 text-sm font-medium text-neutral-700 dark:text-neutral-300 hover:bg-neutral-50 dark:hover:bg-neutral-800"
            >
              Today
            </button>
          </div>

          {/* View Tabs */}
          <div className="flex items-center gap-2 border-b border-neutral-200 dark:border-neutral-700">
            <button
              type="button"
              aria-pressed={viewMode === 'month'}
              onClick={() => setViewMode('month')}
              className={`border-b-2 px-4 py-2 text-sm font-medium ${
                viewMode === 'month'
                  ? 'border-primary-600 dark:border-primary-500 text-primary-600 dark:text-primary-400'
                  : 'border-transparent text-neutral-600 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-neutral-100'
              }`}
            >
              Month View
            </button>
            <button
              type="button"
              aria-pressed={viewMode === 'week'}
              onClick={() => setViewMode('week')}
              className={`border-b-2 px-4 py-2 text-sm font-medium ${
                viewMode === 'week'
                  ? 'border-primary-600 dark:border-primary-500 text-primary-600 dark:text-primary-400'
                  : 'border-transparent text-neutral-600 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-neutral-100'
              }`}
            >
              Week View
            </button>
            <button
              type="button"
              aria-pressed={viewMode === 'list'}
              onClick={() => setViewMode('list')}
              className={`border-b-2 px-4 py-2 text-sm font-medium ${
                viewMode === 'list'
                  ? 'border-primary-600 dark:border-primary-500 text-primary-600 dark:text-primary-400'
                  : 'border-transparent text-neutral-600 dark:text-neutral-400 hover:text-neutral-900 dark:hover:text-neutral-100'
              }`}
            >
              List View
            </button>
          </div>

          {/* Calendar Grid (Month View) */}
          {viewMode === 'month' && (
            <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-4">
              {/* Day headers */}
              <div className="grid grid-cols-7 gap-2 mb-2">
                {['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'].map(day => (
                  <div key={day} className="text-center text-sm font-semibold text-neutral-600 dark:text-neutral-400 py-2">
                    {day}
                  </div>
                ))}
              </div>

              {/* Calendar days */}
              <div className="grid grid-cols-7 gap-2">
                {calendarDays.map((day, index) => {
                  const dayEvents = getEventsForDate(day);
                  const isCurrentMonth = isSameMonth(day, currentDate);
                  const isTodayDate = isToday(day);

                  return (
                    <div
                      key={index}
                      data-testid={`day-${format(day, 'yyyy-MM-dd')}`}
                      onClick={() => setSelectedDate(day)}
                      className={`min-h-[100px] rounded-lg border p-2 cursor-pointer transition-colors ${
                        isTodayDate
                          ? 'border-primary-600 dark:border-primary-500 bg-primary-50 dark:bg-primary-900/20'
                          : selectedDate && isSameDay(day, selectedDate)
                          ? 'border-primary-400 dark:border-primary-600 bg-primary-50 dark:bg-primary-900/20'
                          : isCurrentMonth
                          ? 'border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 hover:bg-neutral-50 dark:hover:bg-neutral-800'
                          : 'border-neutral-100 dark:border-neutral-800 bg-neutral-50 dark:bg-neutral-800'
                      }`}
                    >
                      <div className={`text-sm font-medium mb-1 ${
                        isTodayDate
                          ? 'text-primary-700 dark:text-primary-300'
                          : isCurrentMonth
                          ? 'text-neutral-900 dark:text-neutral-100'
                          : 'text-neutral-400 dark:text-neutral-600'
                      }`}>
                        {format(day, 'd')}
                      </div>
                      <div className="space-y-1">
                        {dayEvents.slice(0, 3).map(event => {
                          const Icon = getEventTypeIcon(event.type);
                          return (
                            <div
                              key={event.id}
                              className={`rounded px-1.5 py-0.5 text-xs font-medium border ${
                                (event.status ?? '').toLowerCase() === 'failed'
                                  ? event.isActive === false
                                    ? 'border-red-400 bg-red-200 text-red-900 dark:border-red-800 dark:bg-red-950/50 dark:text-red-200'
                                    : 'border-red-300 bg-red-100 text-red-700 dark:border-red-700 dark:bg-red-900/30 dark:text-red-300'
                                  : getEventTypeBadge(event.type)
                              }`}
                              title={
                                (event.status ?? '').toLowerCase() === 'failed'
                                  ? event.isActive === false
                                    ? 'Failed — retries exhausted'
                                    : 'Failed — retrying'
                                  : undefined
                              }
                            >
                              <div className="flex items-center gap-1 truncate">
                                <Icon className="h-3 w-3 flex-shrink-0" />
                                <span className="truncate">{event.title}</span>
                                {event.scheduledPost?.has_media && (
                                  <ImageIcon aria-label="Has image" className="h-3 w-3 flex-shrink-0" />
                                )}
                              </div>
                            </div>
                          );
                        })}
                        {dayEvents.length > 3 && (
                          <div className="text-xs text-neutral-500 dark:text-neutral-400 px-1.5">
                            +{dayEvents.length - 3} more
                          </div>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>

              {/* Selected-day detail (Add visual lives here for the month view) */}
              {selectedDate && (
                <div
                  data-testid="selected-day-events"
                  className="mt-4 rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900"
                >
                  <h3 className="border-b border-neutral-200 dark:border-neutral-700 px-4 py-2 text-sm font-semibold text-neutral-900 dark:text-neutral-100">
                    {format(selectedDate, 'EEEE, MMM d, yyyy')}
                  </h3>
                  {getEventsForDate(selectedDate).length > 0 ? (
                    <div className="divide-y divide-neutral-200 dark:divide-neutral-700">
                      {getEventsForDate(selectedDate).map(event => (
                        <EventRow
                          key={event.id}
                          event={event}
                          Icon={getEventTypeIcon(event.type)}
                          onAddVisual={setVisualFor}
                        />
                      ))}
                    </div>
                  ) : (
                    <p className="px-4 py-3 text-sm text-neutral-500 dark:text-neutral-400">
                      No events on this day.
                    </p>
                  )}
                </div>
              )}
            </div>
          )}

          {/* Week View */}
          {viewMode === 'week' && (
            <div
              data-testid="week-grid"
              className="grid gap-2 rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-4 md:grid-cols-7"
            >
              {weekDays.map(day => {
                const dayEvents = getEventsForDate(day).sort(
                  (x, y) => parseISO(x.date).getTime() - parseISO(y.date).getTime()
                );
                return (
                  <div
                    key={day.toISOString()}
                    data-testid={`week-day-${format(day, 'yyyy-MM-dd')}`}
                    className={`min-h-[140px] rounded-lg border p-2 ${
                      isToday(day)
                        ? 'border-primary-600 dark:border-primary-500 bg-primary-50 dark:bg-primary-900/20'
                        : 'border-neutral-200 dark:border-neutral-700'
                    }`}
                  >
                    <div className="mb-2 text-sm font-semibold text-neutral-900 dark:text-neutral-100">
                      {format(day, 'EEE d')}
                    </div>
                    <div className="space-y-1">
                      {dayEvents.map(event => (
                        <div
                          key={event.id}
                          className={`rounded border px-1.5 py-1 text-xs ${getEventTypeBadge(event.type)}`}
                        >
                          <div className="font-medium">{formatTime(event.date)}</div>
                          <div className="break-words">{event.title}</div>
                          {statusBadge(event.status, event.isActive) && (
                            <div className="mt-0.5 font-semibold">
                              {statusBadge(event.status, event.isActive)?.label}
                            </div>
                          )}
                        </div>
                      ))}
                      {dayEvents.length === 0 && (
                        <p className="text-xs text-neutral-400 dark:text-neutral-500">No posts</p>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          {/* List View */}
          {viewMode === 'list' && (
            <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900">
              <div className="divide-y divide-neutral-200 dark:divide-neutral-700">
                {sortedEvents
                  .map(event => {
                    return (
                      <EventRow
                        key={event.id}
                        event={event}
                        Icon={getEventTypeIcon(event.type)}
                        onAddVisual={setVisualFor}
                      />
                    );
                  })}
              </div>
            </div>
          )}
        </div>

        {/* Sidebar - Upcoming Events */}
        <div className="space-y-4">
          <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-4">
            <h3 className="text-lg font-semibold text-neutral-900 dark:text-neutral-100 mb-4">Upcoming Events</h3>
            <div className="space-y-3">
              {upcomingEvents.length > 0 ? (
                upcomingEvents.map(event => {
                  const Icon = getEventTypeIcon(event.type);
                  return (
                    <div key={event.id} className="rounded-lg border border-neutral-200 dark:border-neutral-700 p-3 hover:border-primary-300 dark:hover:border-primary-600 hover:bg-primary-50 dark:hover:bg-primary-900/20 transition-colors cursor-pointer">
                      <div className="flex items-start gap-2 mb-2">
                        <div className={`rounded p-1 ${
                          event.type === 'post' ? 'bg-primary-100 dark:bg-primary-900/20' :
                          event.type === 'deadline' ? 'bg-red-100 dark:bg-red-900/20' :
                          'bg-emerald-100 dark:bg-emerald-900/20'
                        }`}>
                          <Icon className={`h-3 w-3 ${
                            event.type === 'post' ? 'text-primary-600 dark:text-primary-400' :
                            event.type === 'deadline' ? 'text-red-600 dark:text-red-400' :
                            'text-emerald-600 dark:text-emerald-400'
                          }`} />
                        </div>
                        <div className="flex-1 min-w-0">
                          <p className="text-sm font-medium text-neutral-900 dark:text-neutral-100 truncate">{event.title}</p>
                          <p className="text-xs text-neutral-600 dark:text-neutral-400 mt-1">
                            {formatEventWhen(event)}
                          </p>
                        </div>
                      </div>
                      {event.client && (
                        <div className="flex items-center gap-1 text-xs text-neutral-500 dark:text-neutral-400">
                          <span className="truncate">{event.client}</span>
                        </div>
                      )}
                    </div>
                  );
                })
              ) : (
                <div className="text-center py-8">
                  <CalendarIcon className="h-8 w-8 text-neutral-300 dark:text-neutral-700 mx-auto mb-2" />
                  <p className="text-sm text-neutral-500 dark:text-neutral-400">
                    {isError ? 'Schedule unavailable' : 'No upcoming events'}
                  </p>
                </div>
              )}
            </div>
          </div>

          {/* Quick Stats */}
          <div className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-4">
            <h3 className="text-lg font-semibold text-neutral-900 dark:text-neutral-100 mb-4">This Week</h3>
            <div className="space-y-3">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <FileText className="h-4 w-4 text-primary-600 dark:text-primary-400" />
                  <span className="text-sm text-neutral-700 dark:text-neutral-300">Scheduled Posts</span>
                </div>
                <span className="text-sm font-semibold text-neutral-900 dark:text-neutral-100">
                  {isError ? '—' : thisWeekPostCount}
                </span>
              </div>
              {abandonedCount > 0 && (
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-2">
                    <AlertTriangle className="h-4 w-4 text-red-600 dark:text-red-400" />
                    <span className="text-sm text-red-700 dark:text-red-300">Failed — gave up</span>
                  </div>
                  <span
                    className="text-sm font-semibold text-red-700 dark:text-red-300"
                    title="Posts that exhausted their retries — need manual follow-up or cleanup"
                  >
                    {abandonedCount}
                  </span>
                </div>
              )}
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <Clock className="h-4 w-4 text-red-600 dark:text-red-400" />
                  <span className="text-sm text-neutral-700 dark:text-neutral-300">Ready to deliver</span>
                </div>
                <span className="text-sm font-semibold text-neutral-900 dark:text-neutral-100">
                  {filteredEvents.filter(e => e.type === 'deadline').length}
                </span>
              </div>
              {hasTeamEvents && (
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <Users className="h-4 w-4 text-emerald-600 dark:text-emerald-400" />
                  <span className="text-sm text-neutral-700 dark:text-neutral-300">Team Events</span>
                </div>
                <span className="text-sm font-semibold text-neutral-900 dark:text-neutral-100">
                  {filteredEvents.filter(e => e.type === 'team').length}
                </span>
              </div>
              )}
            </div>
          </div>
        </div>
      </div>
      {visualFor && (
        <AddVisualDialog
          key={visualFor.id}
          scheduledPost={visualFor}
          open
          onClose={() => setVisualFor(null)}
        />
      )}
    </div>
  );
}
