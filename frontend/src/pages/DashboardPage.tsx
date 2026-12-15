import { useQuery } from '@tanstack/react-query'
import { Activity, AlertCircle, CheckCircle2, Database, FolderKanban, XCircle } from 'lucide-react'
import { Link } from 'react-router-dom'
import {
  Bar,
  BarChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { dashboardApi } from '../api/client'
import { DEV_PREVIEW_DASHBOARD } from '../api/fixtures'
import { DataTable, type DataTableColumn } from '../components/ui/DataTable'
import { StatCard } from '../components/ui/StatCard'
import { ErrorState, LoadingState, PreviewNoticeBanner } from '../components/ui/StateViews'
import { StatusBadge } from '../components/ui/StatusBadge'
import { useAuth } from '../context/AuthContext'
import type { PipelineRunSummary } from '../types/api'

const RUN_COLUMNS: DataTableColumn<PipelineRunSummary>[] = [
  {
    key: 'run_code',
    header: 'Run Code',
    render: (row) => <span className="font-mono text-xs text-slate-200">{row.run_code}</span>,
  },
  {
    key: 'project_name',
    header: 'Project',
    render: (row) => (
      <Link
        to={`/projects/${row.project_id}`}
        className="font-medium text-sky-400 hover:text-sky-300"
      >
        {row.project_name}
      </Link>
    ),
  },
  {
    key: 'execution_mode',
    header: 'Mode',
    render: (row) => <span className="capitalize text-slate-300">{row.execution_mode}</span>,
  },
  {
    key: 'status',
    header: 'Status',
    render: (row) => <StatusBadge status={row.status} />,
  },
  {
    key: 'counts',
    header: 'Accepted / Rejected',
    render: (row) => (
      <span className="text-xs text-slate-300">
        {row.records_accepted} / <span className="text-rose-300">{row.records_rejected}</span>
      </span>
    ),
  },
]

export function DashboardPage() {
  const { isPreviewMode } = useAuth()

  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: ['dashboard-summary', isPreviewMode],
    queryFn: async () => {
      if (isPreviewMode) {
        return DEV_PREVIEW_DASHBOARD
      }
      return dashboardApi.summary()
    },
    retry: false,
  })

  if (isLoading) {
    return <LoadingState label="Loading workspace overview..." />
  }

  if (isError && !isPreviewMode) {
    return (
      <div className="space-y-4">
        <ErrorState
          title="Dashboard API unavailable"
          message={error instanceof Error ? error.message : 'Failed to load dashboard summary.'}
          onRetry={() => void refetch()}
        />
      </div>
    )
  }

  const summary = data ?? DEV_PREVIEW_DASHBOARD
  const chartData = [...summary.recent_runs].reverse().map((r) => ({
    name: r.run_code,
    Accepted: r.records_accepted,
    Rejected: r.records_rejected,
  }))

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold text-white">Workspace Overview</h1>
          <p className="mt-1 text-sm text-slate-400">
            Monitor retail ETL runs, record quality, and active projects.
          </p>
        </div>
        <div className="flex items-center gap-2 text-xs text-slate-400">
          <span>Latest status:</span>
          <StatusBadge status={summary.latest_status} />
        </div>
      </div>

      {isPreviewMode && <PreviewNoticeBanner />}

      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-5">
        <StatCard label="Total Runs" value={summary.total_runs} icon={Activity} tone="info" />
        <StatCard
          label="Successful Runs"
          value={summary.successful_runs}
          icon={CheckCircle2}
          tone="success"
        />
        <StatCard label="Failed Runs" value={summary.failed_runs} icon={XCircle} tone="danger" />
        <StatCard
          label="Records Processed"
          value={summary.total_records_processed.toLocaleString()}
          icon={Database}
        />
        <StatCard
          label="Records Rejected"
          value={summary.total_records_rejected.toLocaleString()}
          icon={AlertCircle}
          tone="danger"
        />
      </div>

      <div className="grid gap-6 lg:grid-cols-3">
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5 lg:col-span-2">
          <h2 className="text-sm font-semibold text-white">Recent Run Throughput</h2>
          <p className="mt-0.5 text-xs text-slate-400">
            Accepted vs. rejected records across recent executions
          </p>
          <div className="mt-4 h-64 w-full">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={chartData}>
                <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
                <XAxis dataKey="name" stroke="#94a3b8" fontSize={12} />
                <YAxis stroke="#94a3b8" fontSize={12} />
                <Tooltip
                  contentStyle={{
                    backgroundColor: '#0f172a',
                    borderColor: '#334155',
                    color: '#f8fafc',
                    fontSize: '12px',
                  }}
                />
                <Bar dataKey="Accepted" fill="var(--accent-primary)" radius={[4, 4, 0, 0]} />
                <Bar dataKey="Rejected" fill="#fb7185" radius={[4, 4, 0, 0]} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-white">Recent Projects</h2>
            <Link to="/projects" className="text-xs font-medium text-sky-400 hover:text-sky-300">
              View all
            </Link>
          </div>
          <div className="mt-4 space-y-3">
            {summary.recent_projects.map((proj) => (
              <Link
                key={proj.project_id}
                to={`/projects/${proj.project_id}`}
                className="block rounded-lg border border-slate-800 bg-slate-950/60 p-3 hover:border-slate-700 transition-colors"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2 min-w-0">
                    <FolderKanban className="h-4 w-4 shrink-0 text-sky-400" />
                    <span className="truncate text-sm font-medium text-slate-100">
                      {proj.name}
                    </span>
                  </div>
                  <StatusBadge status={proj.last_run_status} />
                </div>
                <p className="mt-1 truncate text-xs text-slate-400">
                  {proj.dataset_count} datasets
                </p>
              </Link>
            ))}
          </div>
        </div>
      </div>

      <div className="space-y-3">
        <h2 className="text-sm font-semibold text-white">Recent Executions</h2>
        <DataTable
          columns={RUN_COLUMNS}
          rows={summary.recent_runs}
          getRowKey={(r) => r.run_id}
          emptyTitle="No pipeline runs yet"
          emptyDescription="Create a project and upload datasets to trigger your first ETL run."
        />
      </div>
    </div>
  )
}
