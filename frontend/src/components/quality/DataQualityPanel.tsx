import { useQuery } from '@tanstack/react-query'
import {
  AlertCircle,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Database,
  Download,
  ShieldAlert,
  ShieldCheck,
} from 'lucide-react'
import { useState } from 'react'
import { ApiClientError, qualityApi } from '../../api/client'
import { useAuth } from '../../context/AuthContext'
import type { QualitySourceName, RejectedRecordItem } from '../../types/api'
import { DataTable, type DataTableColumn } from '../ui/DataTable'
import { StatCard } from '../ui/StatCard'
import { EmptyState, ErrorState, LoadingState } from '../ui/StateViews'

const REJECTED_COLUMNS: DataTableColumn<RejectedRecordItem>[] = [
  {
    key: 'source_name',
    header: 'Source / Row',
    render: (r) => (
      <div className="text-xs">
        <span className="font-semibold capitalize text-slate-200">{r.source_name}</span>
        <span className="ml-1.5 font-mono text-slate-400">#{r.row_number}</span>
      </div>
    ),
  },
  {
    key: 'rejection_reasons',
    header: 'Rejection Reasons',
    render: (r) => (
      <div className="flex flex-wrap gap-1">
        {r.rejection_reasons.map((reason) => (
          <span
            key={reason}
            className="rounded-full border border-rose-500/30 bg-rose-500/10 px-2 py-0.5 text-[11px] text-rose-200"
          >
            {reason}
          </span>
        ))}
      </div>
    ),
  },
  {
    key: 'raw_record',
    header: 'Raw Record Payload',
    render: (r) => (
      <code className="block max-w-md truncate rounded bg-slate-950 px-2 py-1 text-[11px] text-slate-300">
        {JSON.stringify(r.raw_record)}
      </code>
    ),
  },
]

export function DataQualityPanel({ projectId }: { projectId: number }) {
  const { isPreviewMode } = useAuth()
  const [selectedRunId, setSelectedRunId] = useState<number | null>(null)
  const [sourceFilter, setSourceFilter] = useState<QualitySourceName | ''>('')
  const [page, setPage] = useState(1)
  const [downloadError, setDownloadError] = useState<string | null>(null)
  const [downloadingSource, setDownloadingSource] = useState<QualitySourceName | null>(null)

  const runsQuery = useQuery({
    queryKey: ['quality-runs', projectId, isPreviewMode],
    queryFn: async () => {
      if (isPreviewMode) {
        throw new ApiClientError(
          503,
          'PostgreSQL platform persistence is required to inspect data quality.',
          'QUALITY_UNAVAILABLE',
        )
      }
      return qualityApi.listRuns(projectId)
    },
    retry: false,
  })

  const runs = runsQuery.data ?? []
  const activeRun =
    runs.find((r) => r.run_id === selectedRunId) ?? (runs.length > 0 ? runs[0] : null)

  const rejectedQuery = useQuery({
    queryKey: [
      'quality-rejected',
      projectId,
      activeRun?.run_id ?? null,
      sourceFilter,
      page,
      isPreviewMode,
    ],
    queryFn: () =>
      qualityApi.listRejected(projectId, activeRun!.run_id, {
        source_name: sourceFilter || undefined,
        page,
        page_size: 25,
      }),
    enabled: Boolean(activeRun && !isPreviewMode),
    retry: false,
  })

  const handleDownload = async (sourceName: QualitySourceName) => {
    if (!activeRun) return
    setDownloadError(null)
    setDownloadingSource(sourceName)
    try {
      const blob = await qualityApi.downloadCsv(projectId, activeRun.run_id, sourceName)
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `run_${activeRun.run_id}_${sourceName}_rejected.csv`
      document.body.appendChild(a)
      a.click()
      a.remove()
      URL.revokeObjectURL(url)
    } catch (err) {
      setDownloadError(err instanceof Error ? err.message : 'Unable to download CSV artifact.')
    } finally {
      setDownloadingSource(null)
    }
  }

  const isUnavailable =
    runsQuery.isError &&
    runsQuery.error instanceof ApiClientError &&
    (runsQuery.error.status === 503 || runsQuery.error.code === 'QUALITY_UNAVAILABLE')

  if (runsQuery.isLoading) {
    return <LoadingState label="Loading data quality history..." />
  }

  if (isUnavailable) {
    return (
      <div className="rounded-xl border border-amber-500/30 bg-amber-500/10 p-5 text-sm text-amber-200">
        <div className="flex items-start gap-3">
          <Database className="mt-0.5 h-5 w-5 shrink-0 text-amber-400" />
          <div>
            <p className="font-semibold">PostgreSQL Data Quality Unavailable</p>
            <p className="mt-1 text-xs text-amber-200/80">
              {runsQuery.error instanceof Error
                ? runsQuery.error.message
                : 'PostgreSQL platform persistence is required to inspect data quality.'}
            </p>
          </div>
        </div>
      </div>
    )
  }

  if (runsQuery.isError) {
    return (
      <ErrorState
        title="Unable to load data quality"
        message={
          runsQuery.error instanceof Error
            ? runsQuery.error.message
            : 'Failed to load data quality runs.'
        }
        onRetry={() => void runsQuery.refetch()}
      />
    )
  }

  if (!activeRun) {
    return (
      <EmptyState
        title="No ETL runs recorded yet"
        description="Execute an ETL job on the Pipeline Runs tab to inspect validation metrics and quarantined records."
      />
    )
  }

  const rejectedPage = rejectedQuery.data
  const acceptedRecords = activeRun.sources.reduce((sum, src) => sum + src.valid_count, 0)

  return (
    <div className="space-y-5">
      {/* Run Selector */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-slate-900/60 p-4">
        <div>
          <h2 className="text-base font-semibold text-white">ETL Run Data Quality</h2>
          <p className="mt-0.5 text-xs text-slate-400">
            Inspect accepted/rejected counts, validation reasons, and download quarantine CSVs.
          </p>
        </div>

        <label className="flex items-center gap-2 text-xs text-slate-300">
          <span>Run</span>
          <select
            aria-label="Select ETL run"
            value={activeRun.run_id}
            onChange={(e) => {
              setSelectedRunId(Number(e.target.value))
              setPage(1)
            }}
            className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 focus:border-sky-500 focus:outline-none"
          >
            {runs.map((r) => (
              <option key={r.run_id} value={r.run_id}>
                Run #{r.run_id} ({r.status} · {r.run_mode})
              </option>
            ))}
          </select>
        </label>
      </div>

      {/* Run Summary Cards */}
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
        <StatCard
          label="Extracted Records"
          value={activeRun.records_extracted}
          icon={ShieldCheck}
          tone="info"
        />
        <StatCard
          label="Accepted Records"
          value={acceptedRecords}
          icon={CheckCircle2}
          tone="success"
        />
        <StatCard
          label="Rejected Records"
          value={activeRun.records_rejected}
          icon={ShieldAlert}
          tone={activeRun.records_rejected > 0 ? 'danger' : 'neutral'}
        />
        <StatCard
          label="Warehouse Rows Upserted"
          value={activeRun.records_loaded}
          icon={Database}
          tone="neutral"
        />
        <StatCard
          label="Run Status"
          value={activeRun.status}
          icon={AlertCircle}
          tone={activeRun.status === 'success' ? 'success' : 'danger'}
        />
      </div>

      {activeRun.error_message && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-4 py-3 text-xs text-rose-200">
          Run Error: {activeRun.error_message}
        </div>
      )}

      {downloadError && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-4 py-3 text-xs text-rose-200">
          {downloadError}
        </div>
      )}

      {/* Per-Source Quality Cards */}
      {activeRun.sources.length === 0 ? (
        <EmptyState
          title="No source quality breakdown for this run"
          description="This run either failed before transformation or predates Phase 4C quality persistence."
        />
      ) : (
        <div className="grid gap-4 md:grid-cols-3">
          {activeRun.sources.map((src) => (
            <div
              key={src.source_name}
              className="rounded-xl border border-slate-800 bg-slate-900/60 p-4"
            >
              <div className="flex items-center justify-between gap-2">
                <h3 className="text-sm font-semibold capitalize text-white">{src.source_name}</h3>
                <span className="text-xs text-slate-400">
                  {src.rejection_rate_pct.toFixed(1)}% rejected
                </span>
              </div>
              <div className="mt-2 grid grid-cols-3 gap-2 text-xs">
                <div>
                  <div className="text-slate-400">Input</div>
                  <div className="font-mono font-semibold text-slate-200">{src.input_count}</div>
                </div>
                <div>
                  <div className="text-slate-400">Valid</div>
                  <div className="font-mono font-semibold text-emerald-300">{src.valid_count}</div>
                </div>
                <div>
                  <div className="text-slate-400">Rejected</div>
                  <div className="font-mono font-semibold text-rose-300">{src.rejected_count}</div>
                </div>
              </div>

              {Object.keys(src.rejection_summary).length > 0 && (
                <div className="mt-3 space-y-1 border-t border-slate-800 pt-2">
                  {Object.entries(src.rejection_summary).map(([reason, count]) => (
                    <div key={reason} className="flex justify-between text-[11px] text-slate-300">
                      <span className="truncate">{reason}</span>
                      <span className="font-mono text-rose-300">{count}</span>
                    </div>
                  ))}
                </div>
              )}

              {src.has_artifact && (
                <button
                  type="button"
                  disabled={downloadingSource === src.source_name}
                  onClick={() => void handleDownload(src.source_name)}
                  className="mt-3 inline-flex w-full items-center justify-center gap-1.5 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-50"
                >
                  <Download className="h-3.5 w-3.5" />
                  <span>
                    {downloadingSource === src.source_name
                      ? 'Downloading...'
                      : 'Download Rejected CSV'}
                  </span>
                </button>
              )}
            </div>
          ))}
        </div>
      )}

      {/* Rejected Records Table */}
      <div className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h3 className="text-sm font-semibold text-white">Quarantined Records</h3>
          <select
            aria-label="Filter rejected records by source"
            value={sourceFilter}
            onChange={(e) => {
              setSourceFilter(e.target.value as QualitySourceName | '')
              setPage(1)
            }}
            className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 focus:border-sky-500 focus:outline-none"
          >
            <option value="">All Sources</option>
            <option value="products">Products</option>
            <option value="customers">Customers</option>
            <option value="orders">Orders</option>
          </select>
        </div>

        {rejectedQuery.isLoading ? (
          <LoadingState label="Loading quarantined records..." />
        ) : rejectedQuery.isError ? (
          <ErrorState
            title="Unable to load quarantined records"
            message={
              rejectedQuery.error instanceof Error
                ? rejectedQuery.error.message
                : 'Failed to load rejected records.'
            }
            onRetry={() => void rejectedQuery.refetch()}
          />
        ) : !rejectedPage || rejectedPage.total === 0 ? (
          <EmptyState
            title="No quarantined records"
            description="All records for this selection passed validation."
          />
        ) : (
          <>
            <DataTable
              columns={REJECTED_COLUMNS}
              rows={rejectedPage.items}
              getRowKey={(r) => r.rejected_id}
            />
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-slate-900/50 px-4 py-2.5 text-xs text-slate-400">
              <span>
                Page <strong className="text-slate-200">{rejectedPage.page}</strong> of{' '}
                <strong className="text-slate-200">{Math.max(rejectedPage.total_pages, 1)}</strong>{' '}
                · {rejectedPage.total} rejected records
              </span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  disabled={rejectedPage.page <= 1}
                  onClick={() => setPage((p) => Math.max(1, p - 1))}
                  className="inline-flex items-center gap-1 rounded-lg border border-slate-700 px-2.5 py-1 text-xs text-slate-200 hover:bg-slate-800 disabled:opacity-40"
                >
                  <ChevronLeft className="h-3.5 w-3.5" />
                  <span>Previous</span>
                </button>
                <button
                  type="button"
                  disabled={rejectedPage.page >= rejectedPage.total_pages}
                  onClick={() => setPage((p) => p + 1)}
                  className="inline-flex items-center gap-1 rounded-lg border border-slate-700 px-2.5 py-1 text-xs text-slate-200 hover:bg-slate-800 disabled:opacity-40"
                >
                  <span>Next</span>
                  <ChevronRight className="h-3.5 w-3.5" />
                </button>
              </div>
            </div>
          </>
        )}
      </div>
    </div>
  )
}
