/* eslint-disable react-refresh/only-export-components -- route config module: exports a route array alongside its private redirect component. */
import { Navigate, useLocation, type RouteObject } from 'react-router-dom';

/**
 * Redirects a legacy top-level URL to its `/dashboard/...` equivalent, keeping
 * the query string and hash so deep links such as `?tab=credits` survive.
 * Landing on `/dashboard/...` means the existing ProtectedRoute guard (and its
 * `?next=` validator) applies to signed-out visitors.
 *
 * @param props.to - The dashboard path to redirect to.
 */
function LegacyRedirect({ to }: { to: string }) {
  const { search, hash } = useLocation();
  return <Navigate to={`${to}${search}${hash}`} replace />;
}

/** Natural top-level URLs that are aliases of dashboard pages (not real routes). */
export const legacyAliasRoutes: RouteObject[] = [
  { path: '/settings', element: <LegacyRedirect to="/dashboard/settings" /> },
  { path: '/clients', element: <LegacyRedirect to="/dashboard/clients" /> },
];
