import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Play, RefreshCw } from 'lucide-react'
import { useState } from 'react'
import { jobsApi } from '../../api/client'
import { useAuth } from '../../context/AuthContext'
import type { ExecutionMode, Job, JobStatus } from '../../types/api'
import { DataTable, type DataTableColumn } from '../ui/DataTable'
import { EmptyState, ErrorState, LoadingState } from '../ui/StateViews'
import { StatusBadge } from '../ui/StatusBadge'

const ACTIVE_STATUSES = new Set<JobStatus>([
  'queued',
  'validating',
  'extracting',
  'transforming',
  'loading',
])

const JOB_COLUMNS: DataTableColumn<Job>[] = [
  {
    key: 'job_id',
    header: 'Job',
    render: (row) => (
      <div className="font-mono text-xs text-slate-200">
        #{row.job_id}
        {row.run_id !== null && (
          <span className="ml-1.5 text-slate-400">(run {row.run_id})</span>
        )}
      </div>
    ),
  },
  {
    key: 'execution_mode',
    header: 'Mode',
    render: (row) => <span className="capitalize text-slate-300">{row.execution_mode}</span>,
  },
  {
    key: 'status',
    header: 'Status / Stage',
    render: (row) => (
      <div className="flex flex-col gap-1">
        <StatusBadge status={row.status} />
        <span className="text-[11px] text-slate-400">
          stage: {row.current_stage} · attempt {row.attempt_count}/{row.max_attempts}
        </span>
      </div>
    ),
  },
  {
    key: 'counts',
    header: 'Processed / Accepted / Rejected',
    render: (row) => (
      <span className="text-xs text-slate-300">
        {row.records_processed} /{' '}
        <span className="text-emerald-300">{row.records_accepted}</span> /{' '}
        <span className="text-rose-300">{row.records_rejected}</span>
      </span>
    ),
  },
  {
    key: 'timing',
    header: 'Started / Finished',
    render: (row) => (
      <div className="text-xs text-slate-400">
        <div>{row.started_at ? new Date(row.started_at).toLocaleString() : 'Queued'}</div>
        {row.finished_at && (
          <div className="text-slate-500">
            Done: {new Date(row.finished_at).toLocaleString()}
          </div>
        )}
        {row.error_message && (
          <div className="mt-1 max-w-xs truncate text-rose-300" title={row.error_message}>
            {row.error_message}
          </div>
        )}
      </div>
    ),
  },
]

export function JobRunsPanel({ projectId }: { projectId: number }) {
  const { isPreviewMode } = useAuth()
  const queryClient = useQueryClient()
  const [mode, setMode] = useState<ExecutionMode>('incremental')

  const {
    data: jobs = [],
    isLoading,
    isError,
    error,
    refetch,
  } = useQuery({
    queryKey: ['project-jobs', projectId, isPreviewMode],
    queryFn: async () => {
      if (isPreviewMode) {
        return [] as Job[]
      }
      return jobsApi.list(projectId)
    },
    refetchInterval: (query) => {
      const list = query.state.data ?? []
      const hasActive = list.some((j) => ACTIVE_STATUSES.has(j.status))
      return hasActive ? 3000 : false
    },
    retry: false,
  })

  const submitMutation = useMutation({
    mutationFn: (executionMode: ExecutionMode) =>
      jobsApi.submit(projectId, { execution_mode: executionMode }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['project-jobs', projectId] })
      void queryClient.invalidateQueries({ queryKey: ['project', projectId] })
      void queryClient.invalidateQueries({ queryKey: ['dashboard-summary'] })
    },
  })

  const hasActiveJob = jobs.some((j) => ACTIVE_STATUSES.has(j.status))

  if (isLoading) {
    return <LoadingState label="Loading pipeline jobs..." />
  }

  if (isError) {
    return (
      <ErrorState
        title="Unable to load pipeline jobs"
        message={error instanceof Error ? error.message : 'Failed to fetch jobs.'}
        onRetry={() => void refetch()}
      />
    )
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-4 rounded-xl border border-slate-800 bg-slate-900/60 p-4">
        <div>
          <h2 className="text-base font-semibold text-white">Asynchronous ETL Execution</h2>
          <p className="mt-0.5 text-xs text-slate-400">
            Queue a background ETL job for this project. Ensure Customers and Orders CSVs are mapped first.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-3">
          <label className="flex items-center gap-2 text-xs text-slate-300">
            <span>Mode</span>
            <select
              value={mode}
              onChange={(e) => setMode(e.target.value as ExecutionMode)}
              disabled={isPreviewMode || submitMutation.isPending}
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 focus:border-sky-500 focus:outline-none"
            >
              <option value="incremental">Incremental</option>
              <option value="full">Full Load</option>
            </select>
          </label>

          <button
            type="button"
            disabled={isPreviewMode || submitMutation.isPending || hasActiveJob}
            onClick={() => submitMutation.mutate(mode)}
            className="inline-flex items-center gap-1.5 rounded-lg bg-sky-500 px-3.5 py-1.5 text-xs font-semibold text-slate-950 transition hover:bg-sky-400 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <Play className="h-3.5 w-3.5" />
            <span>
              {submitMutation.isPending
                ? 'Submitting...'
                : hasActiveJob
                  ? 'Job Active'
                  : 'Run ETL Pipeline'}
            </span>
          </button>

          <button
            type="button"
            onClick={() => void refetch()}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            <span>Refresh</span>
          </button>
        </div>
      </div>

      {submitMutation.isError && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-4 py-3 text-xs text-rose-200">
          {submitMutation.error instanceof Error
            ? submitMutation.error.message
            : 'Failed to submit ETL job.'}
        </div>
      )}

      {submitMutation.isSuccess && (
        <div className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-4 py-3 text-xs text-emerald-200">
          Job #{submitMutation.data.job_id} queued ({submitMutation.data.execution_mode} mode). Waiting for background worker.
        </div>
      )}

      {jobs.length === 0 ? (
        <EmptyState
          title="No ETL jobs yet"
          description={
            isPreviewMode
              ? 'Sign in to a live backend to submit and monitor background ETL jobs.'
              : 'Map your project datasets and click Run ETL Pipeline to start your first background job.'
          }
        />
      ) : (
        <DataTable columns={JOB_COLUMNS} rows={jobs} getRowKey={(r) => r.job_id} />
      )}
    </div>
  )
}
