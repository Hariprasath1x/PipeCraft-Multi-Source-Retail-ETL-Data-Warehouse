import type { JobStatus } from '../../types/api'

const STATUS_STYLES: Record<JobStatus, string> = {
  completed: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30',
  failed: 'bg-rose-500/15 text-rose-300 border-rose-500/30',
  queued: 'bg-slate-500/15 text-slate-300 border-slate-500/30',
  validating: 'bg-sky-500/15 text-sky-300 border-sky-500/30',
  extracting: 'bg-indigo-500/15 text-indigo-300 border-indigo-500/30',
  transforming: 'bg-amber-500/15 text-amber-300 border-amber-500/30',
  loading: 'bg-cyan-500/15 text-cyan-300 border-cyan-500/30',
}

export function StatusBadge({ status }: { status: JobStatus | null }) {
  if (!status) {
    return (
      <span className="inline-flex items-center rounded-full border border-slate-700 bg-slate-800/60 px-2.5 py-0.5 text-xs font-medium text-slate-400">
        No runs
      </span>
    )
  }

  return (
    <span
      className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-medium capitalize ${STATUS_STYLES[status]}`}
    >
      {status}
    </span>
  )
}
