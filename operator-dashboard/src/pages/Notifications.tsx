import { Bell } from 'lucide-react';

/**
 * Notifications & Tasks placeholder.
 *
 * There is no notifications or tasks API yet, so this page is an honest
 * "coming soon" state rather than demo data with inert controls (Bugs #307/#317).
 */
export default function Notifications() {
  return (
    <div className="p-6">
      <h1 className="text-2xl font-bold text-neutral-900 dark:text-neutral-100">Notifications</h1>
      <div className="mt-6 flex flex-col items-center rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-12 text-center">
        <Bell className="h-10 w-10 text-neutral-400" aria-hidden="true" />
        <h2 className="mt-4 text-lg font-semibold text-neutral-900 dark:text-neutral-100">Coming soon</h2>
        <p className="mt-2 max-w-md text-sm text-neutral-600 dark:text-neutral-400">
          In-app notifications and task assignments are in development. For now, track progress
          from your projects and content review pages.
        </p>
      </div>
    </div>
  );
}
