This document has been consolidated into docs/IMPLEMENTATION_CONSOLIDATED.md and archived at docs/archive/implementation/Project_operator-dashboard_README.md.


## Notifications

The bell in the header (`src/components/layout/NotificationBell.tsx`) polls the unread count and links to the Notifications page (`/dashboard/notifications`), which lists every alert. Settings → Notifications (`src/components/settings/NotificationsTab.tsx`) holds one "Email me" switch per event type, loaded and saved through `src/api/notifications.ts` (`GET`/`PUT /api/notifications/preferences`); Save sends only the switches you changed. Emails need `APP_BASE_URL` set on the instance.
