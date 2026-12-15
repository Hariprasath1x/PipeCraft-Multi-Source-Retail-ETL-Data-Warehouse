import type { LucideIcon } from 'lucide-react'

interface StatCardProps {
  label: string
  value: string | number
  subtext?: string
  icon: LucideIcon
  tone?: 'neutral' | 'success' | 'danger' | 'info'
}

const TONE_ICON_STYLES: Record<NonNullable<StatCardProps['tone']>, string> = {
  neutral: 'bg-slate-800 text-slate-300',
  success: 'bg-emerald-500/15 text-emerald-400',
  danger: 'bg-rose-500/15 text-rose-400',
  info: 'bg-sky-500/15 text-sky-400',
}

export function StatCard({
  label,
  value,
  subtext,
  icon: Icon,
  tone = 'neutral',
}: StatCardProps) {
  return (
    <div className="rounded-xl border border-[var(--border-default)] bg-[var(--bg-surface)] p-5">
      <div className="flex items-start justify-between gap-3">
        <div>
          <p className="text-xs font-medium uppercase tracking-wider text-slate-400">{label}</p>
          <p className="mt-2 text-2xl font-semibold text-slate-100">{value}</p>
          {subtext && <p className="mt-1 text-xs text-slate-400">{subtext}</p>}
        </div>
        <div className={`rounded-lg p-2.5 ${TONE_ICON_STYLES[tone]}`}>
          <Icon className="h-5 w-5" />
        </div>
      </div>
    </div>
  )
}
