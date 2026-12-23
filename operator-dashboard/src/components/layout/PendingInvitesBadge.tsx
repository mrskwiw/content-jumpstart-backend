import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { Mail } from 'lucide-react';
import { TEAM_KEYS, teamsApi } from '@/api/teams';
import { shouldRetryQuery } from '@/providers/queryClient';

/** Props for {@link PendingInvitesBadge}. */
export interface PendingInvitesBadgeProps {
  /** Poll interval in ms (false disables polling), from the user's auto-refresh preference. */
  refetchInterval?: number | false;
}

/**
 * Header badge counting the signed-in user's pending team invitations (BUGS #320),
 * linking to the Team page where they can accept or decline. Hidden when the count
 * is 0 or the query fails.
 *
 * @param props - Optional poll interval
 * @returns The badge link, or null
 */
export default function PendingInvitesBadge({ refetchInterval = false }: PendingInvitesBadgeProps) {
  const { data, isError } = useQuery({
    queryKey: TEAM_KEYS.myInvites,
    queryFn: () => teamsApi.listMyInvites(),
    refetchInterval,
    retry: shouldRetryQuery,
  });

  const count = data?.invites.length ?? 0;
  if (isError || count === 0) return null;

  const label = `${count} pending team invitation${count === 1 ? '' : 's'}`;
  return (
    <Link
      to="/dashboard/team"
      aria-label={label}
      title={label}
      className="inline-flex items-center gap-1 rounded-md border border-primary-200 bg-primary-50 px-2.5 py-1.5 text-xs font-semibold text-primary-700 hover:bg-primary-100 dark:border-primary-800 dark:bg-primary-900/30 dark:text-primary-300 dark:hover:bg-primary-900/50"
    >
      <Mail className="h-4 w-4" aria-hidden="true" />
      {count}
    </Link>
  );
}
