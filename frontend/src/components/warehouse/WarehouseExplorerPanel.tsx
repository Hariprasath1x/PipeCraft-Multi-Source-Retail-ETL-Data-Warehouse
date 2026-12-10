import { useQuery } from '@tanstack/react-query'
import {
  ArrowDownUp,
  ChevronLeft,
  ChevronRight,
  Database,
  Package,
  Receipt,
  Search,
  Users,
} from 'lucide-react'
import { useEffect, useState } from 'react'
import { ApiClientError, warehouseApi } from '../../api/client'
import { useAuth } from '../../context/AuthContext'
import type {
  PaginatedWarehouseResponse,
  SortDir,
  WarehouseCustomer,
  WarehouseProduct,
  WarehouseSale,
} from '../../types/api'
import { DataTable, type DataTableColumn } from '../ui/DataTable'
import { EmptyState, ErrorState, LoadingState } from '../ui/StateViews'

type ExplorerEntity = 'products' | 'customers' | 'sales'

const INR_FORMATTER = new Intl.NumberFormat('en-IN', {
  style: 'currency',
  currency: 'INR',
  maximumFractionDigits: 2,
})

function formatInr(value: number): string {
  return INR_FORMATTER.format(value)
}

function formatDate(value: string | null): string {
  if (!value) return '—'
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return value
  return parsed.toLocaleDateString()
}

function useDebouncedValue<T>(value: T, delayMs = 300): T {
  const [debounced, setDebounced] = useState(value)
  useEffect(() => {
    const timer = setTimeout(() => setDebounced(value), delayMs)
    return () => clearTimeout(timer)
  }, [value, delayMs])
  return debounced
}

const PRODUCT_COLUMNS: DataTableColumn<WarehouseProduct>[] = [
  {
    key: 'product_id',
    header: 'ID',
    render: (r) => <span className="font-mono text-xs text-slate-300">{r.product_id}</span>,
  },
  {
    key: 'title',
    header: 'Product',
    render: (r) => (
      <div>
        <div className="font-medium text-slate-100">{r.title}</div>
        <div className="text-[11px] text-slate-400">
          {r.brand} · SKU: {r.sku ?? '—'}
        </div>
      </div>
    ),
  },
  {
    key: 'category',
    header: 'Category',
    render: (r) => <span className="text-xs text-slate-300">{r.category}</span>,
  },
  {
    key: 'unit_price',
    header: 'Unit Price',
    render: (r) => <span className="font-mono text-xs text-slate-200">{formatInr(r.unit_price)}</span>,
  },
  {
    key: 'stock',
    header: 'Stock / Status',
    render: (r) => (
      <div className="text-xs">
        <span className="font-medium text-slate-200">{r.stock}</span>
        <span className="ml-1.5 text-slate-400">{r.availability_status ?? '—'}</span>
      </div>
    ),
  },
  {
    key: 'updated_at',
    header: 'Updated',
    render: (r) => <span className="text-xs text-slate-400">{formatDate(r.updated_at)}</span>,
  },
]

const CUSTOMER_COLUMNS: DataTableColumn<WarehouseCustomer>[] = [
  {
    key: 'customer_id',
    header: 'Customer ID',
    render: (r) => <span className="font-mono text-xs text-slate-300">{r.customer_id}</span>,
  },
  {
    key: 'full_name',
    header: 'Customer',
    render: (r) => (
      <div>
        <div className="font-medium text-slate-100">{r.full_name}</div>
        <div className="text-[11px] text-slate-400">{r.email}</div>
      </div>
    ),
  },
  {
    key: 'location',
    header: 'Location',
    render: (r) => (
      <span className="text-xs text-slate-300">
        {[r.city, r.country].filter(Boolean).join(', ') || '—'}
      </span>
    ),
  },
  {
    key: 'segment',
    header: 'Segment',
    render: (r) => (
      <span className="rounded-full border border-slate-700 bg-slate-800 px-2 py-0.5 text-[11px] text-slate-200">
        {r.segment ?? 'Unassigned'}
      </span>
    ),
  },
  {
    key: 'signup_date',
    header: 'Signup Date',
    render: (r) => <span className="text-xs text-slate-400">{formatDate(r.signup_date)}</span>,
  },
]

const SALES_COLUMNS: DataTableColumn<WarehouseSale>[] = [
  {
    key: 'order_id',
    header: 'Order / Line',
    render: (r) => (
      <div className="font-mono text-xs text-slate-200">
        {r.order_id} <span className="text-slate-500">#{r.order_item_id}</span>
      </div>
    ),
  },
  {
    key: 'order_date',
    header: 'Order Date',
    render: (r) => <span className="text-xs text-slate-300">{formatDate(r.order_date)}</span>,
  },
  {
    key: 'product',
    header: 'Product',
    render: (r) => (
      <div>
        <div className="text-xs font-medium text-slate-100">{r.product_title}</div>
        <div className="text-[11px] text-slate-400">
          #{r.product_id} · {r.product_category}
        </div>
      </div>
    ),
  },
  {
    key: 'customer',
    header: 'Customer',
    render: (r) => (
      <div>
        <div className="text-xs text-slate-200">{r.customer_name}</div>
        <div className="font-mono text-[11px] text-slate-400">{r.customer_id}</div>
      </div>
    ),
  },
  {
    key: 'amounts',
    header: 'Qty / Price / Net',
    render: (r) => (
      <div className="text-xs">
        <span className="text-slate-300">
          {r.quantity} × {formatInr(r.unit_price)}
        </span>
        <div className="font-mono font-semibold text-emerald-300">{formatInr(r.net_amount)}</div>
      </div>
    ),
  },
  {
    key: 'order_status',
    header: 'Status',
    render: (r) => (
      <span className="rounded-full border border-slate-700 bg-slate-800 px-2 py-0.5 text-[11px] capitalize text-slate-200">
        {r.order_status}
      </span>
    ),
  },
]

const SORT_OPTIONS: Record<ExplorerEntity, { value: string; label: string }[]> = {
  products: [
    { value: 'product_id', label: 'Product ID' },
    { value: 'title', label: 'Title' },
    { value: 'unit_price', label: 'Unit Price' },
    { value: 'stock', label: 'Stock' },
    { value: 'updated_at', label: 'Updated At' },
  ],
  customers: [
    { value: 'customer_id', label: 'Customer ID' },
    { value: 'full_name', label: 'Full Name' },
    { value: 'signup_date', label: 'Signup Date' },
    { value: 'updated_at', label: 'Updated At' },
  ],
  sales: [
    { value: 'order_date', label: 'Order Date' },
    { value: 'net_amount', label: 'Net Amount' },
    { value: 'quantity', label: 'Quantity' },
    { value: 'order_id', label: 'Order ID' },
  ],
}

export function WarehouseExplorerPanel({ projectId }: { projectId: number }) {
  const { isPreviewMode } = useAuth()
  const [entity, setEntity] = useState<ExplorerEntity>('products')
  const [page, setPage] = useState(1)
  const pageSize = 25

  // Per-entity sort defaults
  const [sortBy, setSortBy] = useState<string>('product_id')
  const [sortDir, setSortDir] = useState<SortDir>('asc')

  // Product filters
  const [prodSearch, setProdSearch] = useState('')
  const [prodCategory, setProdCategory] = useState('')
  const debouncedProdSearch = useDebouncedValue(prodSearch)
  const debouncedProdCategory = useDebouncedValue(prodCategory)

  // Customer filters
  const [custSearch, setCustSearch] = useState('')
  const [custSegment, setCustSegment] = useState('')
  const [custCountry, setCustCountry] = useState('')
  const debouncedCustSearch = useDebouncedValue(custSearch)
  const debouncedCustSegment = useDebouncedValue(custSegment)
  const debouncedCustCountry = useDebouncedValue(custCountry)

  // Sales filters
  const [salesOrderId, setSalesOrderId] = useState('')
  const [salesStatus, setSalesStatus] = useState('')
  const [dateFrom, setDateFrom] = useState('')
  const [dateTo, setDateTo] = useState('')
  const debouncedSalesOrderId = useDebouncedValue(salesOrderId)
  const debouncedSalesStatus = useDebouncedValue(salesStatus)

  const handleEntityChange = (next: ExplorerEntity) => {
    setEntity(next)
    setPage(1)
    if (next === 'products') {
      setSortBy('product_id')
      setSortDir('asc')
    } else if (next === 'customers') {
      setSortBy('customer_id')
      setSortDir('asc')
    } else {
      setSortBy('order_date')
      setSortDir('desc')
    }
  }

  const clearCurrentFilters = () => {
    setPage(1)
    if (entity === 'products') {
      setProdSearch('')
      setProdCategory('')
    } else if (entity === 'customers') {
      setCustSearch('')
      setCustSegment('')
      setCustCountry('')
    } else {
      setSalesOrderId('')
      setSalesStatus('')
      setDateFrom('')
      setDateTo('')
    }
  }

  const hasActiveFilters =
    entity === 'products'
      ? Boolean(debouncedProdSearch.trim() || debouncedProdCategory.trim())
      : entity === 'customers'
        ? Boolean(
            debouncedCustSearch.trim() ||
              debouncedCustSegment.trim() ||
              debouncedCustCountry.trim(),
          )
        : Boolean(
            debouncedSalesOrderId.trim() ||
              debouncedSalesStatus.trim() ||
              dateFrom ||
              dateTo,
          )

  const { data, isLoading, isError, error, refetch } = useQuery<
    PaginatedWarehouseResponse<WarehouseProduct | WarehouseCustomer | WarehouseSale>
  >({
    queryKey: [
      'warehouse-explorer',
      projectId,
      entity,
      page,
      pageSize,
      sortBy,
      sortDir,
      debouncedProdSearch,
      debouncedProdCategory,
      debouncedCustSearch,
      debouncedCustSegment,
      debouncedCustCountry,
      debouncedSalesOrderId,
      debouncedSalesStatus,
      dateFrom,
      dateTo,
      isPreviewMode,
    ],
    queryFn: async () => {
      if (isPreviewMode) {
        throw new ApiClientError(
          503,
          'PostgreSQL platform persistence is required to explore warehouse data.',
          'WAREHOUSE_UNAVAILABLE',
        )
      }
      if (entity === 'products') {
        return warehouseApi.products(projectId, {
          page,
          page_size: pageSize,
          search: debouncedProdSearch.trim() || undefined,
          category: debouncedProdCategory.trim() || undefined,
          sort_by: sortBy,
          sort_dir: sortDir,
        })
      }
      if (entity === 'customers') {
        return warehouseApi.customers(projectId, {
          page,
          page_size: pageSize,
          search: debouncedCustSearch.trim() || undefined,
          segment: debouncedCustSegment.trim() || undefined,
          country: debouncedCustCountry.trim() || undefined,
          sort_by: sortBy,
          sort_dir: sortDir,
        })
      }
      return warehouseApi.sales(projectId, {
        page,
        page_size: pageSize,
        order_id: debouncedSalesOrderId.trim() || undefined,
        order_status: debouncedSalesStatus.trim() || undefined,
        date_from: dateFrom || undefined,
        date_to: dateTo || undefined,
        sort_by: sortBy,
        sort_dir: sortDir,
      })
    },
    retry: false,
  })

  const isUnavailable =
    isError &&
    error instanceof ApiClientError &&
    (error.status === 503 || error.code === 'WAREHOUSE_UNAVAILABLE')

  return (
    <div className="space-y-4">
      {/* Sub-tabs */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-slate-900/60 p-3">
        <div className="flex flex-wrap gap-2" role="tablist" aria-label="Warehouse tables">
          {(
            [
              { id: 'products', label: 'Products', icon: Package },
              { id: 'customers', label: 'Customers', icon: Users },
              { id: 'sales', label: 'Sales Facts', icon: Receipt },
            ] as const
          ).map(({ id, label, icon: Icon }) => {
            const active = entity === id
            return (
              <button
                key={id}
                type="button"
                role="tab"
                aria-selected={active}
                onClick={() => handleEntityChange(id)}
                className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition ${
                  active
                    ? 'bg-sky-500 text-slate-950'
                    : 'border border-slate-700 bg-slate-950 text-slate-300 hover:bg-slate-800'
                }`}
              >
                <Icon className="h-3.5 w-3.5" />
                <span>{label}</span>
              </button>
            )
          })}
        </div>

        {/* Sort Controls */}
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <label className="flex items-center gap-1.5 text-slate-400">
            <span>Sort</span>
            <select
              aria-label="Sort by"
              value={sortBy}
              onChange={(e) => {
                setSortBy(e.target.value)
                setPage(1)
              }}
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 focus:border-sky-500 focus:outline-none"
            >
              {SORT_OPTIONS[entity].map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </label>
          <button
            type="button"
            aria-label="Toggle sort direction"
            onClick={() => {
              setSortDir((prev) => (prev === 'asc' ? 'desc' : 'asc'))
              setPage(1)
            }}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200 hover:bg-slate-800"
          >
            <ArrowDownUp className="h-3.5 w-3.5" />
            <span className="uppercase">{sortDir}</span>
          </button>
        </div>
      </div>

      {/* Filters Bar */}
      <div className="flex flex-wrap items-end gap-3 rounded-xl border border-slate-800 bg-slate-900/40 p-3">
        {entity === 'products' && (
          <>
            <label className="flex min-w-[200px] flex-1 flex-col gap-1 text-[11px] text-slate-400">
              <span>Search title, SKU, or brand</span>
              <div className="relative">
                <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" />
                <input
                  type="text"
                  value={prodSearch}
                  onChange={(e) => {
                    setProdSearch(e.target.value)
                    setPage(1)
                  }}
                  placeholder="Search products..."
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 py-1.5 pl-8 pr-3 text-xs text-slate-100 placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
                />
              </div>
            </label>
            <label className="flex w-44 flex-col gap-1 text-[11px] text-slate-400">
              <span>Category</span>
              <input
                type="text"
                value={prodCategory}
                onChange={(e) => {
                  setProdCategory(e.target.value)
                  setPage(1)
                }}
                placeholder="Exact category..."
                className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
              />
            </label>
          </>
        )}

        {entity === 'customers' && (
          <>
            <label className="flex min-w-[200px] flex-1 flex-col gap-1 text-[11px] text-slate-400">
              <span>Search name, email, or customer ID</span>
              <div className="relative">
                <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" />
                <input
                  type="text"
                  value={custSearch}
                  onChange={(e) => {
                    setCustSearch(e.target.value)
                    setPage(1)
                  }}
                  placeholder="Search customers..."
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 py-1.5 pl-8 pr-3 text-xs text-slate-100 placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
                />
              </div>
            </label>
            <label className="flex w-40 flex-col gap-1 text-[11px] text-slate-400">
              <span>Segment</span>
              <input
                type="text"
                value={custSegment}
                onChange={(e) => {
                  setCustSegment(e.target.value)
                  setPage(1)
                }}
                placeholder="e.g. Consumer"
                className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
              />
            </label>
            <label className="flex w-40 flex-col gap-1 text-[11px] text-slate-400">
              <span>Country</span>
              <input
                type="text"
                value={custCountry}
                onChange={(e) => {
                  setCustCountry(e.target.value)
                  setPage(1)
                }}
                placeholder="e.g. USA"
                className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
              />
            </label>
          </>
        )}

        {entity === 'sales' && (
          <>
            <label className="flex min-w-[160px] flex-1 flex-col gap-1 text-[11px] text-slate-400">
              <span>Order ID</span>
              <input
                type="text"
                value={salesOrderId}
                onChange={(e) => {
                  setSalesOrderId(e.target.value)
                  setPage(1)
                }}
                placeholder="Filter order ID..."
                className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
              />
            </label>
            <label className="flex w-36 flex-col gap-1 text-[11px] text-slate-400">
              <span>Order Status</span>
              <input
                type="text"
                value={salesStatus}
                onChange={(e) => {
                  setSalesStatus(e.target.value)
                  setPage(1)
                }}
                placeholder="e.g. completed"
                className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
              />
            </label>
            <label className="flex w-36 flex-col gap-1 text-[11px] text-slate-400">
              <span>Date From</span>
              <input
                type="date"
                value={dateFrom}
                onChange={(e) => {
                  setDateFrom(e.target.value)
                  setPage(1)
                }}
                className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 focus:border-sky-500 focus:outline-none"
              />
            </label>
            <label className="flex w-36 flex-col gap-1 text-[11px] text-slate-400">
              <span>Date To</span>
              <input
                type="date"
                value={dateTo}
                onChange={(e) => {
                  setDateTo(e.target.value)
                  setPage(1)
                }}
                className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 focus:border-sky-500 focus:outline-none"
              />
            </label>
          </>
        )}

        {hasActiveFilters && (
          <button
            type="button"
            onClick={clearCurrentFilters}
            className="rounded-lg border border-slate-700 px-3 py-1.5 text-xs text-slate-300 hover:bg-slate-800"
          >
            Clear filters
          </button>
        )}
      </div>

      {/* Content States */}
      {isLoading ? (
        <LoadingState label={`Loading warehouse ${entity}...`} />
      ) : isUnavailable ? (
        <div className="rounded-xl border border-amber-500/30 bg-amber-500/10 p-5 text-sm text-amber-200">
          <div className="flex items-start gap-3">
            <Database className="mt-0.5 h-5 w-5 shrink-0 text-amber-400" />
            <div>
              <p className="font-semibold">PostgreSQL Warehouse Unavailable</p>
              <p className="mt-1 text-xs text-amber-200/80">
                {error instanceof Error
                  ? error.message
                  : 'PostgreSQL platform persistence is required to explore warehouse tables.'}
              </p>
            </div>
          </div>
        </div>
      ) : isError ? (
        <ErrorState
          title={`Unable to load warehouse ${entity}`}
          message={error instanceof Error ? error.message : 'Warehouse query failed.'}
          onRetry={() => void refetch()}
        />
      ) : !data || data.total === 0 ? (
        hasActiveFilters ? (
          <EmptyState
            title="No matching warehouse records"
            description="No records matched your current search or filter criteria."
            action={
              <button
                type="button"
                onClick={clearCurrentFilters}
                className="rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700"
              >
                Clear filters
              </button>
            }
          />
        ) : (
          <EmptyState
            title="Warehouse is empty for this project"
            description="Run an ETL pipeline job on the Pipeline Runs tab to load products, customers, and sales facts."
          />
        )
      ) : (
        <>
          {entity === 'products' && (
            <DataTable
              columns={PRODUCT_COLUMNS}
              rows={data.items as WarehouseProduct[]}
              getRowKey={(r) => r.product_id}
            />
          )}
          {entity === 'customers' && (
            <DataTable
              columns={CUSTOMER_COLUMNS}
              rows={data.items as WarehouseCustomer[]}
              getRowKey={(r) => r.customer_id}
            />
          )}
          {entity === 'sales' && (
            <DataTable
              columns={SALES_COLUMNS}
              rows={data.items as WarehouseSale[]}
              getRowKey={(r) => `${r.order_id}:${r.order_item_id}`}
            />
          )}

          {/* Pagination Footer */}
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-slate-900/50 px-4 py-2.5 text-xs text-slate-400">
            <span>
              Page <strong className="text-slate-200">{data.page}</strong> of{' '}
              <strong className="text-slate-200">{Math.max(data.total_pages, 1)}</strong> ·{' '}
              {data.total} total records
            </span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={data.page <= 1}
                onClick={() => setPage((p) => Math.max(1, p - 1))}
                className="inline-flex items-center gap-1 rounded-lg border border-slate-700 px-2.5 py-1 text-xs text-slate-200 hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-40"
              >
                <ChevronLeft className="h-3.5 w-3.5" />
                <span>Previous</span>
              </button>
              <button
                type="button"
                disabled={data.page >= data.total_pages}
                onClick={() => setPage((p) => p + 1)}
                className="inline-flex items-center gap-1 rounded-lg border border-slate-700 px-2.5 py-1 text-xs text-slate-200 hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-40"
              >
                <span>Next</span>
                <ChevronRight className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>
        </>
      )}
    </div>
  )
}
