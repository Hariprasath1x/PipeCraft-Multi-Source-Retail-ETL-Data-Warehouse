import type { ReactNode } from 'react'
import { EmptyState, LoadingState } from './StateViews'

export interface DataTableColumn<T> {
  key: string
  header: string
  render: (row: T) => ReactNode
  className?: string
}

interface DataTableProps<T> {
  columns: DataTableColumn<T>[]
  rows: T[]
  getRowKey: (row: T) => string | number
  isLoading?: boolean
  emptyTitle?: string
  emptyDescription?: string
}

export function DataTable<T>({
  columns,
  rows,
  getRowKey,
  isLoading = false,
  emptyTitle = 'No records found',
  emptyDescription = 'There is no data to display yet.',
}: DataTableProps<T>) {
  if (isLoading) {
    return <LoadingState label="Loading table data..." />
  }

  if (rows.length === 0) {
    return <EmptyState title={emptyTitle} description={emptyDescription} />
  }

  return (
    <div className="overflow-x-auto rounded-xl border border-[var(--border-default)] bg-[var(--bg-surface)]">
      <table className="min-w-full divide-y divide-slate-800 text-left text-sm">
        <thead className="bg-[var(--bg-surface-secondary)] text-xs font-semibold uppercase tracking-wider text-[var(--text-muted)]">
          <tr>
            {columns.map((col) => (
              <th key={col.key} className={`px-4 py-3 ${col.className ?? ''}`}>
                {col.header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-slate-800/70 text-slate-200">
          {rows.map((row) => (
            <tr key={getRowKey(row)} className="hover:bg-slate-800/40 transition-colors">
              {columns.map((col) => (
                <td key={col.key} className={`px-4 py-3 whitespace-nowrap ${col.className ?? ''}`}>
                  {col.render(row)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
