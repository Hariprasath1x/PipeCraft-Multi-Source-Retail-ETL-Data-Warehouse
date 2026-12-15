import { useQuery } from '@tanstack/react-query'
import { BarChart3, Database, IndianRupee, Package, ShoppingCart, TrendingUp } from 'lucide-react'
import { useState } from 'react'
import {
  Bar,
  BarChart,
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { analyticsApi, ApiClientError } from '../../api/client'
import { useAuth } from '../../context/AuthContext'
import type { CustomerSegmentItem, TopProductAnalytics } from '../../types/api'
import { DataTable, type DataTableColumn } from '../ui/DataTable'
import { StatCard } from '../ui/StatCard'
import { EmptyState, ErrorState, LoadingState } from '../ui/StateViews'

const INR_FORMATTER = new Intl.NumberFormat('en-IN', {
  style: 'currency',
  currency: 'INR',
  maximumFractionDigits: 2,
})

function formatInr(value: number): string {
  return INR_FORMATTER.format(value)
}

const TOP_PRODUCT_COLUMNS: DataTableColumn<TopProductAnalytics>[] = [
  {
    key: 'title',
    header: 'Product',
    render: (r) => (
      <div>
        <div className="font-medium text-slate-100">{r.title}</div>
        <div className="text-[11px] text-slate-400">
          #{r.product_id} · {r.category} · {r.brand}
        </div>
      </div>
    ),
  },
  {
    key: 'orders',
    header: 'Orders / Units',
    render: (r) => (
      <span className="text-xs text-slate-300">
        {r.order_count} orders · {r.units_sold} units
      </span>
    ),
  },
  {
    key: 'net_revenue',
    header: 'Net Revenue',
    render: (r) => (
      <span className="font-mono text-xs font-semibold text-emerald-300">
        {formatInr(r.net_revenue)}
      </span>
    ),
  },
]

const SEGMENT_COLUMNS: DataTableColumn<CustomerSegmentItem>[] = [
  {
    key: 'segment',
    header: 'Segment',
    render: (r) => <span className="font-medium text-slate-100">{r.segment}</span>,
  },
  {
    key: 'customers',
    header: 'Customers / Orders',
    render: (r) => (
      <span className="text-xs text-slate-300">
        {r.customers_with_orders} customers with orders · {r.total_orders} orders
      </span>
    ),
  },
  {
    key: 'net_revenue',
    header: 'Net Revenue / AOV',
    render: (r) => (
      <div className="text-xs">
        <div className="font-mono font-semibold text-sky-300">{formatInr(r.net_revenue)}</div>
        <div className="text-[11px] text-slate-400">AOV: {formatInr(r.avg_order_value)}</div>
      </div>
    ),
  },
]

export function AnalyticsDashboardPanel({ projectId }: { projectId: number }) {
  const { isPreviewMode } = useAuth()
  const [dateFrom, setDateFrom] = useState('')
  const [dateTo, setDateTo] = useState('')
  const [orderStatus, setOrderStatus] = useState('')

  const hasFilters = Boolean(dateFrom || dateTo || orderStatus.trim())

  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: ['project-analytics', projectId, dateFrom, dateTo, orderStatus, isPreviewMode],
    queryFn: async () => {
      if (isPreviewMode) {
        throw new ApiClientError(
          503,
          'PostgreSQL platform persistence is required to view retail analytics.',
          'ANALYTICS_UNAVAILABLE',
        )
      }
      return analyticsApi.overview(projectId, {
        date_from: dateFrom || undefined,
        date_to: dateTo || undefined,
        order_status: orderStatus.trim() || undefined,
      })
    },
    retry: false,
  })

  const clearFilters = () => {
    setDateFrom('')
    setDateTo('')
    setOrderStatus('')
  }

  const isUnavailable =
    isError &&
    error instanceof ApiClientError &&
    (error.status === 503 || error.code === 'ANALYTICS_UNAVAILABLE')

  return (
    <div className="space-y-5">
      {/* Filter Bar */}
      <div className="flex flex-wrap items-end justify-between gap-3 rounded-xl border border-slate-800 bg-slate-900/60 p-4">
        <div>
          <h2 className="text-base font-semibold text-white">Retail Analytics</h2>
          <p className="mt-0.5 text-xs text-slate-400">
            Net revenue, distinct order volume, product category share, and customer segments.
          </p>
        </div>

        <div className="flex flex-wrap items-end gap-3">
          <label className="flex flex-col gap-1 text-[11px] text-slate-400">
            <span>Date From</span>
            <input
              type="date"
              aria-label="Date From"
              value={dateFrom}
              onChange={(e) => setDateFrom(e.target.value)}
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 focus:border-sky-500 focus:outline-none"
            />
          </label>
          <label className="flex flex-col gap-1 text-[11px] text-slate-400">
            <span>Date To</span>
            <input
              type="date"
              aria-label="Date To"
              value={dateTo}
              onChange={(e) => setDateTo(e.target.value)}
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 focus:border-sky-500 focus:outline-none"
            />
          </label>
          <label className="flex flex-col gap-1 text-[11px] text-slate-400">
            <span>Order Status</span>
            <input
              type="text"
              aria-label="Order Status"
              value={orderStatus}
              onChange={(e) => setOrderStatus(e.target.value)}
              placeholder="All statuses"
              className="w-36 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
            />
          </label>
          {hasFilters && (
            <button
              type="button"
              onClick={clearFilters}
              className="rounded-lg border border-slate-700 px-3 py-1.5 text-xs text-slate-300 hover:bg-slate-800"
            >
              Clear filters
            </button>
          )}
        </div>
      </div>

      {isLoading ? (
        <LoadingState label="Computing retail analytics..." />
      ) : isUnavailable ? (
        <div className="rounded-xl border border-amber-500/30 bg-amber-500/10 p-5 text-sm text-amber-200">
          <div className="flex items-start gap-3">
            <Database className="mt-0.5 h-5 w-5 shrink-0 text-amber-400" />
            <div>
              <p className="font-semibold">PostgreSQL Analytics Unavailable</p>
              <p className="mt-1 text-xs text-amber-200/80">
                {error instanceof Error
                  ? error.message
                  : 'PostgreSQL platform persistence is required to view retail analytics.'}
              </p>
            </div>
          </div>
        </div>
      ) : isError ? (
        <ErrorState
          title="Unable to load retail analytics"
          message={error instanceof Error ? error.message : 'Failed to load analytics.'}
          onRetry={() => void refetch()}
        />
      ) : !data || data.kpis.total_orders === 0 ? (
        hasFilters ? (
          <EmptyState
            title="No sales match these filters"
            description="Adjust the date range or order status filter to view analytics."
            action={
              <button
                type="button"
                onClick={clearFilters}
                className="rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700"
              >
                Clear filters
              </button>
            }
          />
        ) : (
          <EmptyState
            title="No warehouse sales data yet"
            description="Run an ETL job on the Pipeline Runs tab to populate warehouse facts and unlock analytics."
          />
        )
      ) : (
        <>
          {/* KPI Cards */}
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <StatCard
              label="Total Net Revenue"
              value={formatInr(data.kpis.total_net_revenue)}
              icon={IndianRupee}
              tone="success"
            />
            <StatCard
              label="Total Orders"
              value={data.kpis.total_orders}
              icon={ShoppingCart}
              tone="info"
            />
            <StatCard
              label="Total Units Sold"
              value={data.kpis.total_units_sold}
              icon={Package}
              tone="neutral"
            />
            <StatCard
              label="Average Order Value"
              value={formatInr(data.kpis.avg_order_value)}
              icon={TrendingUp}
              tone="info"
            />
          </div>

          {/* Charts */}
          <div className="grid gap-5 lg:grid-cols-2">
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
              <div className="mb-3 flex items-center gap-2 text-sm font-semibold text-white">
                <TrendingUp className="h-4 w-4 text-sky-400" />
                <span>Monthly Net Revenue Trend</span>
              </div>
              <div className="h-64 w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <LineChart data={data.monthly_trend}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
                    <XAxis dataKey="sales_month" stroke="#94a3b8" fontSize={11} />
                    <YAxis stroke="#94a3b8" fontSize={11} />
                    <Tooltip
                      contentStyle={{
                        backgroundColor: '#0f172a',
                        borderColor: '#334155',
                        fontSize: '12px',
                      }}
                    />
                    <Line
                      type="monotone"
                      dataKey="monthly_net_revenue"
                      name="Net Revenue (INR)"
                      stroke="var(--accent-primary)"
                      strokeWidth={2}
                      dot={{ r: 3 }}
                    />
                  </LineChart>
                </ResponsiveContainer>
              </div>
            </div>

            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
              <div className="mb-3 flex items-center gap-2 text-sm font-semibold text-white">
                <BarChart3 className="h-4 w-4 text-emerald-400" />
                <span>Revenue by Product Category</span>
              </div>
              <div className="h-64 w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={data.category_performance}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
                    <XAxis dataKey="category" stroke="#94a3b8" fontSize={11} />
                    <YAxis stroke="#94a3b8" fontSize={11} />
                    <Tooltip
                      contentStyle={{
                        backgroundColor: '#0f172a',
                        borderColor: '#334155',
                        fontSize: '12px',
                      }}
                    />
                    <Bar
                      dataKey="net_revenue"
                      name="Net Revenue (INR)"
                      fill="#10b981"
                      radius={[4, 4, 0, 0]}
                    />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </div>
          </div>

          {/* Tables */}
          <div className="grid gap-5 lg:grid-cols-2">
            <div className="space-y-2">
              <h3 className="text-sm font-semibold text-white">Top-Selling Products</h3>
              <DataTable
                columns={TOP_PRODUCT_COLUMNS}
                rows={data.top_products}
                getRowKey={(r) => r.product_id}
              />
            </div>
            <div className="space-y-2">
              <h3 className="text-sm font-semibold text-white">Customer Segment Performance</h3>
              <DataTable
                columns={SEGMENT_COLUMNS}
                rows={data.customer_segments}
                getRowKey={(r) => r.segment}
              />
            </div>
          </div>
        </>
      )}
    </div>
  )
}
