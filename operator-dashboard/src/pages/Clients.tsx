import { lastProjectActivity } from '@/utils/clientActivity';
import { useState, useMemo } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { ROUTES } from '@/config/routes';
import { clientsApi } from '@/api/clients';
import { useRestoreClient } from '@/hooks/useRestoreClient';
import { projectsApi } from '@/api/projects';
import {
  Users,
  Search,
  Plus,
  ArrowUpDown,
  Mail,
  Briefcase,
  TrendingUp,
} from 'lucide-react';
import { DeleteClientDialog } from '@/components/DeleteClientDialog';
import { exportClientData, downloadClientData } from '@/api/privacyApi';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { formatDistanceToNow } from 'date-fns';
import { Button, Card, CardContent, QueryErrorState, Table, TableHeader, TableBody, TableHead, TableRow, TableCell } from '@/components/ui';
import { QuickActionsDropdown } from '@/components/ui/QuickActionsDropdown';

/** Shown in place of a project-derived metric whose query failed - never a misleading 0 (Bug #301). */
const UNAVAILABLE = '—';

interface ClientWithMetrics {
  id: string;
  name: string;
  email?: string;
  /** Derived: 'active' when the client has ongoing projects; undefined when metrics are unavailable. */
  status?: 'active' | 'inactive';
  tags?: string[];
  totalProjects: number;
  activeProjects: number;
  completedProjects: number;
  totalRevenue: number;
  lastActivity?: Date;
}

export default function Clients() {
  const navigate = useNavigate();
  const [searchQuery, setSearchQuery] = useState('');
  const [statusFilter, setStatusFilter] = useState<string>('all');
  const [sortBy, setSortBy] = useState<'name' | 'projects' | 'revenue' | 'activity'>('name');
  const [sortOrder, setSortOrder] = useState<'asc' | 'desc'>('asc');
  const [deleteDialogOpen, setDeleteDialogOpen] = useState(false);
  const [selectedClient, setSelectedClient] = useState<ClientWithMetrics | null>(null);
  const [showArchived, setShowArchived] = useState(false);
  const queryClient = useQueryClient();

  // One archive path: the row menu and the dialog both archive (recoverable via Restore).
  const archiveMutation = useMutation({
    mutationFn: (clientId: string) => clientsApi.archive(clientId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['clients'] });
      toast.success('Client archived');
      setDeleteDialogOpen(false);
    },
    onError: () => toast.error('Failed to archive client'),
  });

  const restoreMutation = useRestoreClient();

  const handleExportClientData = async () => {
    if (!selectedClient) return;
    try {
      const data = await exportClientData(selectedClient.id);
      downloadClientData(data, selectedClient.name);
      toast.success('Client data exported successfully');
    } catch {
      toast.error('Failed to export client data');
    }
  };


  // Fetch data
  const clientsQuery = useQuery({
    queryKey: ['clients', showArchived],
    queryFn: () => clientsApi.list(showArchived),
  });
  const clients = useMemo(() => clientsQuery.data ?? [], [clientsQuery.data]);

  const projectsQuery = useQuery({
    // Per-client metrics are derived from this list, so fetch the server max (100)
    // rather than the default page of 20 (BUGS #267). Past 100 projects this needs
    // server-side per-client counts.
    queryKey: ['projects', 'all', 100],
    queryFn: () => projectsApi.list({ page_size: 100 }),
  });

  const projects = useMemo(() => projectsQuery.data?.items ?? [], [projectsQuery.data]);

  // Bug #301: a failed (e.g. rate-limited) load must not render as "No clients
  // found" or zero metrics. A failed client list replaces the page body with an
  // error + Retry; a failed project list keeps the clients visible but shows its
  // own error and renders the project-derived metrics as unavailable, not 0.
  const clientsFailed = clientsQuery.isError;
  const metricsFailed = projectsQuery.isError;
  const metric = (value: number | string): number | string => (metricsFailed ? UNAVAILABLE : value);

  // Calculate metrics for each client
  const clientsWithMetrics: ClientWithMetrics[] = useMemo(() => {
    return clients.map(client => {
      const clientProjects = projects.filter(p => p.clientId === client.id);
      const activeProjects = clientProjects.filter(p =>
        p.status !== 'delivered' && p.status !== 'exported'
      ).length;
      const completedProjects = clientProjects.filter(p =>
        p.status === 'delivered' || p.status === 'exported'
      ).length;

      // Revenue from actual project total_price stored at creation time
      const totalRevenue = clientProjects
        .filter(p => p.status === 'delivered' || p.status === 'exported')
        .reduce((sum, p) => sum + (p.totalPrice ?? 0), 0);



      return {
        id: client.id,
        name: client.name,
        email: client.email || undefined,
        // The API has no client status; "active" matches the Active Clients stat
        // (ongoing work). Unknown while the project metrics are unavailable.
        status: metricsFailed ? undefined : activeProjects > 0 ? 'active' : 'inactive',
        totalProjects: clientProjects.length,
        activeProjects,
        completedProjects,
        totalRevenue,
        lastActivity: lastProjectActivity(clientProjects),
      };
    });
  }, [clients, projects, metricsFailed]);

  // Apply filters and search
  const filteredClients = useMemo(() => {
    let filtered = clientsWithMetrics;

    // Search filter
    if (searchQuery) {
      const query = searchQuery.toLowerCase();
      filtered = filtered.filter(client =>
        client.name.toLowerCase().includes(query) ||
        client.email?.toLowerCase().includes(query)
      );
    }

    // Status filter
    if (statusFilter !== 'all') {
      filtered = filtered.filter(client => client.status === statusFilter);
    }

    // Sort
    filtered.sort((a, b) => {
      let comparison = 0;

      switch (sortBy) {
        case 'name':
          comparison = a.name.localeCompare(b.name);
          break;
        case 'projects':
          comparison = a.totalProjects - b.totalProjects;
          break;
        case 'revenue':
          comparison = a.totalRevenue - b.totalRevenue;
          break;
        case 'activity':
          comparison = (a.lastActivity?.getTime() || 0) - (b.lastActivity?.getTime() || 0);
          break;
      }

      return sortOrder === 'asc' ? comparison : -comparison;
    });

    return filtered;
  }, [clientsWithMetrics, searchQuery, statusFilter, sortBy, sortOrder]);

  const toggleSort = (field: typeof sortBy) => {
    if (sortBy === field) {
      setSortOrder(sortOrder === 'asc' ? 'desc' : 'asc');
    } else {
      setSortBy(field);
      setSortOrder('asc');
    }
  };

  // Calculate summary stats
  // Totals come from the full list, not the search/status-filtered view (Bug #307).
  const clientsLoading = clientsQuery.isPending; // no data yet (incl. paused offline), never an empty state
  const totalClients = clientsWithMetrics.length;
  const activeClients = clientsWithMetrics.filter(c => c.activeProjects > 0).length;
  const avgProjectsPerClient = totalClients > 0
    ? Math.round(clientsWithMetrics.reduce((sum, c) => sum + c.totalProjects, 0) / totalClients * 10) / 10
    : 0;

  return (
    <div className="space-y-6">
      {/* Header */}
      <header className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-semibold text-neutral-900 dark:text-neutral-100">Clients</h1>
          <p className="text-sm text-neutral-600 dark:text-neutral-400">
            Manage client relationships and project history
          </p>
        </div>
        <div className="flex gap-2">
          <button
            onClick={() => setShowArchived(!showArchived)}
            className={`inline-flex items-center gap-1.5 rounded-md border px-3 py-2 text-sm font-medium transition-colors ${showArchived ? 'border-amber-400 bg-amber-50 dark:bg-amber-900/20 text-amber-700 dark:text-amber-300' : 'border-neutral-300 dark:border-neutral-600 text-neutral-600 dark:text-neutral-400 hover:bg-neutral-50 dark:hover:bg-neutral-800'}`}
          >
            {showArchived ? 'Hide Archived' : 'Show Archived'}
          </button>
          <Button variant="primary" onClick={() => navigate(ROUTES.CLIENT_NEW)}>
            <Plus className="h-4 w-4" />
            Add Client
          </Button>
        </div>
      </header>

      {clientsFailed ? (
        <QueryErrorState
          title="Couldn't load your clients"
          error={clientsQuery.error}
          onRetry={() => {
            void clientsQuery.refetch();
            if (metricsFailed) void projectsQuery.refetch();
          }}
          retrying={clientsQuery.isFetching}
        />
      ) : (
      <>
      {metricsFailed && (
        <QueryErrorState
          title="Couldn't load project metrics"
          error={projectsQuery.error}
          onRetry={() => {
            void projectsQuery.refetch();
          }}
          retrying={projectsQuery.isFetching}
        />
      )}
      {/* Summary Stats */}
      <div className="grid gap-4 md:grid-cols-4">
        <Card>
          <CardContent className="p-4">
            <div className="flex items-center gap-3">
              <div className="rounded-lg bg-primary-100 dark:bg-primary-900/20 p-2">
                <Users className="h-5 w-5 text-primary-600 dark:text-primary-400" />
              </div>
              <div>
                <div className="text-sm font-medium text-neutral-600 dark:text-neutral-400">Total Clients</div>
                <div className="text-2xl font-semibold text-neutral-900 dark:text-neutral-100">{clientsLoading ? UNAVAILABLE : totalClients}</div>
              </div>
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardContent className="p-4">
            <div className="flex items-center gap-3">
              <div className="rounded-lg bg-emerald-100 dark:bg-emerald-900/20 p-2">
                <TrendingUp className="h-5 w-5 text-emerald-600 dark:text-emerald-400" />
              </div>
              <div>
                <div className="text-sm font-medium text-neutral-600 dark:text-neutral-400">Active Clients</div>
                <div className="text-2xl font-semibold text-neutral-900 dark:text-neutral-100">{clientsLoading ? UNAVAILABLE : metric(activeClients)}</div>
                <div className="text-xs text-neutral-500 dark:text-neutral-400">with ongoing work</div>
              </div>
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardContent className="p-4">
            <div className="flex items-center gap-3">
              <div className="rounded-lg bg-indigo-100 dark:bg-indigo-900/20 p-2">
                <Briefcase className="h-5 w-5 text-indigo-600 dark:text-indigo-400" />
              </div>
              <div>
                <div className="text-sm font-medium text-neutral-600 dark:text-neutral-400">Avg Projects</div>
                <div className="text-2xl font-semibold text-neutral-900 dark:text-neutral-100">{clientsLoading ? UNAVAILABLE : metric(avgProjectsPerClient)}</div>
                <div className="text-xs text-neutral-500 dark:text-neutral-400">per client</div>
              </div>
            </div>
          </CardContent>
        </Card>
      </div>

      {/* Search and Filters */}
      <div className="flex items-center gap-4">
        <div className="relative flex-1">
          <Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-neutral-400 dark:text-neutral-500" />
          <input
            type="text"
            aria-label="Search clients"
            placeholder="Search clients by name or email..."
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            className="w-full rounded-lg border border-neutral-300 dark:border-neutral-700 bg-white dark:bg-neutral-800 text-neutral-900 dark:text-neutral-100 pl-10 pr-4 py-2 text-sm focus:border-primary-500 focus:outline-none focus:ring-2 focus:ring-primary-500/20"
          />
        </div>

        <select
          aria-label="Filter by status"
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
          className="rounded-lg border border-neutral-300 dark:border-neutral-700 bg-white dark:bg-neutral-800 text-neutral-900 dark:text-neutral-100 px-4 py-2 text-sm font-medium hover:bg-neutral-50 dark:hover:bg-neutral-700 focus:border-primary-500 focus:outline-none focus:ring-2 focus:ring-primary-500/20"
        >
          <option value="all">All Statuses</option>
          <option value="active">Active</option>
          <option value="inactive">Inactive</option>
        </select>
      </div>

      {/* Clients Table */}
      <Card>
        <CardContent className="p-0">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead
                  onClick={() => toggleSort('name')}
                  className="cursor-pointer hover:bg-neutral-100 dark:hover:bg-neutral-700"
                >
                  <div className="flex items-center gap-2">
                    Client Name
                    <ArrowUpDown className="h-3 w-3" />
                  </div>
                </TableHead>
                <TableHead>Contact</TableHead>
                <TableHead>Status</TableHead>
                <TableHead
                  onClick={() => toggleSort('projects')}
                  className="cursor-pointer hover:bg-neutral-100 dark:hover:bg-neutral-700"
                >
                  <div className="flex items-center gap-2">
                    Projects
                    <ArrowUpDown className="h-3 w-3" />
                  </div>
                </TableHead>
                <TableHead
                  onClick={() => toggleSort('activity')}
                  className="cursor-pointer hover:bg-neutral-100 dark:hover:bg-neutral-700"
                >
                  <div className="flex items-center gap-2">
                    Last Activity
                    <ArrowUpDown className="h-3 w-3" />
                  </div>
                </TableHead>
                <TableHead className="text-right">Actions</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {clientsLoading ? (
                <TableRow>
                  <TableCell colSpan={6} className="text-center py-12">
                    <p role="status" className="text-sm text-neutral-500 dark:text-neutral-400">
                      Loading clients…
                    </p>
                  </TableCell>
                </TableRow>
              ) : filteredClients.length === 0 ? (
                <TableRow>
                  <TableCell colSpan={6} className="text-center py-12">
                    <div className="flex flex-col items-center">
                      <Users className="h-12 w-12 text-neutral-300 dark:text-neutral-600 mb-2" />
                      <p className="text-sm font-medium text-neutral-900 dark:text-neutral-100">
                        {showArchived && !searchQuery && statusFilter === 'all' ? 'No archived clients' : 'No clients found'}
                      </p>
                      <p className="text-xs text-neutral-500 dark:text-neutral-400">
                        {searchQuery || statusFilter !== 'all'
                          ? 'Try adjusting your filters'
                          : showArchived
                            ? 'Archived clients will appear here'
                            : 'Add your first client to get started'}
                      </p>
                    </div>
                  </TableCell>
                </TableRow>
              ) : (
                filteredClients.map((client) => (
                  <TableRow
                    key={client.id}
                    onClick={() => navigate(ROUTES.CLIENT_DETAIL(client.id))}
                    className="cursor-pointer"
                  >
                    <TableCell>
                      <div className="flex items-center">
                        <div className="flex-shrink-0 h-10 w-10 rounded-full bg-primary-100 dark:bg-primary-900/20 flex items-center justify-center">
                          <span className="text-sm font-semibold text-primary-600 dark:text-primary-400">
                            {client.name.charAt(0).toUpperCase()}
                          </span>
                        </div>
                        <div className="ml-4">
                          <div className="text-sm font-medium text-neutral-900 dark:text-neutral-100 hover:text-primary-600 dark:hover:text-primary-400">
                            {client.name}
                          </div>
                        </div>
                      </div>
                    </TableCell>
                    <TableCell>
                      {client.email ? (
                        <div className="flex items-center gap-2 text-sm text-neutral-600 dark:text-neutral-400">
                          <Mail className="h-4 w-4" />
                          {client.email}
                        </div>
                      ) : (
                        <span className="text-sm text-neutral-400 dark:text-neutral-500">No email</span>
                      )}
                    </TableCell>
                    <TableCell>
                      <div className={`inline-flex items-center gap-1 text-xs font-semibold
                        ${client.status === 'active' ? 'text-emerald-700 dark:text-emerald-400' : 'text-neutral-500 dark:text-neutral-400'}
                      `}>
                        <span className={`h-2 w-2 rounded-full ${client.status === 'active' ? 'bg-emerald-500' : 'bg-neutral-400'}`}></span>
                        {client.status === 'active' ? 'Active' : client.status === 'inactive' ? 'Inactive' : UNAVAILABLE}
                      </div>
                    </TableCell>
                    <TableCell>
                      <div className="text-sm text-neutral-900 dark:text-neutral-100">
                        <span className="font-semibold">{metric(client.totalProjects)}</span> total
                      </div>
                      {!metricsFailed && client.activeProjects > 0 && (
                        <div className="text-xs text-amber-600 dark:text-amber-400">
                          {client.activeProjects} active
                        </div>
                      )}
                    </TableCell>
                    <TableCell className="text-neutral-500 dark:text-neutral-400">
                      {metricsFailed ? (
                        UNAVAILABLE
                      ) : client.lastActivity ? (
                        formatDistanceToNow(client.lastActivity, { addSuffix: true })
                      ) : (
                        <span className="text-neutral-400 dark:text-neutral-500">No activity</span>
                      )}
                    </TableCell>
                    <TableCell className="text-right">
                      <QuickActionsDropdown
                        size="sm"
                        actions={[
                          {
                            label: 'View Details',
                            icon: 'view',
                            onClick: () => navigate(ROUTES.CLIENT_DETAIL(client.id)),
                          },
                          {
                            label: 'Create Project',
                            icon: 'edit',
                            onClick: () => navigate(ROUTES.WIZARD, { state: { clientId: client.id, clientName: client.name } }),
                          },
                          {
                            label: 'Send Email',
                            icon: 'external',
                            onClick: () => {
                              if (client.email) {
                                window.location.href = `mailto:${client.email}`;
                              } else {
                                alert('No email address available for this client');
                              }
                            },
                            dividerAfter: true,
                          },
                          {
                            label: 'Export Profile',
                            icon: 'download',
                            onClick: async () => {
                              try {
                                const { blob, filename } = await clientsApi.exportProfile(client.id);
                                const url = window.URL.createObjectURL(blob);
                                const a = document.createElement('a');
                                a.href = url;
                                a.download = filename;
                                document.body.appendChild(a);
                                a.click();
                                window.URL.revokeObjectURL(url);
                                document.body.removeChild(a);
                              } catch (error) {
                                console.error('Export failed:', error);
                                alert('Failed to export client profile');
                              }
                            },
                          },
                          showArchived
                            ? {
                                label: 'Restore',
                                icon: 'archive',
                                onClick: () => restoreMutation.mutate(client.id),
                                disabled: restoreMutation.isPending,
                              }
                            : {
                                label: 'Archive Client',
                                icon: 'archive',
                                variant: 'danger',
                                onClick: () => {
                                  setSelectedClient(client);
                                  setDeleteDialogOpen(true);
                                },
                              },
                        ]}
                      />
                    </TableCell>
                  </TableRow>
                ))
              )}
            </TableBody>
          </Table>
        </CardContent>
      </Card>

      {/* Results Count */}
      {!clientsLoading && filteredClients.length > 0 && (
        <div className="text-sm text-neutral-600 dark:text-neutral-400 text-center">
          Showing {filteredClients.length} of {clientsWithMetrics.length} client{clientsWithMetrics.length !== 1 ? 's' : ''}
        </div>
      )}
      </>
      )}

      {/* Delete Client Dialog */}
      {selectedClient && (
        <DeleteClientDialog
          open={deleteDialogOpen}
          onOpenChange={setDeleteDialogOpen}
          clientId={selectedClient.id}
          clientName={selectedClient.name}
          projectCount={metricsFailed ? undefined : selectedClient.totalProjects}
          onConfirmDelete={async () => { await archiveMutation.mutateAsync(selectedClient.id); }}
          onExportData={handleExportClientData}
        />
      )}
    </div>
  );
}
