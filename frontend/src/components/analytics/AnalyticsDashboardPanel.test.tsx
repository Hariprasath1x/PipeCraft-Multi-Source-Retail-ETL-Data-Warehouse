import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { analyticsApi, ApiClientError } from '../../api/client'
import { AuthProvider } from '../../context/AuthContext'
import { AnalyticsDashboardPanel } from './AnalyticsDashboardPanel'

globalThis.ResizeObserver = class ResizeObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}

function renderPanel(projectId = 10) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <AuthProvider>
          <AnalyticsDashboardPanel projectId={projectId} />
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('AnalyticsDashboardPanel', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('renders loading then empty warehouse state', async () => {
    vi.spyOn(analyticsApi, 'overview').mockResolvedValue({
      kpis: {
        total_orders: 0,
        total_order_items: 0,
        total_units_sold: 0,
        gross_revenue: 0,
        total_discounts: 0,
        total_net_revenue: 0,
        avg_order_value: 0,
      },
      monthly_trend: [],
      top_products: [],
      category_performance: [],
      customer_segments: [],
    })

    renderPanel(10)
    expect(screen.getByText(/Computing retail analytics/i)).toBeInTheDocument()
    expect(await screen.findByText(/No warehouse sales data yet/i)).toBeInTheDocument()
  })

  it('renders ANALYTICS_UNAVAILABLE (503) state cleanly', async () => {
    vi.spyOn(analyticsApi, 'overview').mockRejectedValue(
      new ApiClientError(
        503,
        'PostgreSQL platform persistence is required to view retail analytics.',
        'ANALYTICS_UNAVAILABLE',
      ),
    )

    renderPanel(10)
    expect(await screen.findByText(/PostgreSQL Analytics Unavailable/i)).toBeInTheDocument()
  })

  it('renders error retry, KPI cards, charts, tables, and applies date filter', async () => {
    const spy = vi
      .spyOn(analyticsApi, 'overview')
      .mockRejectedValueOnce(new Error('Query timeout'))
      .mockResolvedValue({
        kpis: {
          total_orders: 2,
          total_order_items: 3,
          total_units_sold: 4,
          gross_revenue: 2900,
          total_discounts: 115,
          total_net_revenue: 2785,
          avg_order_value: 1392.5,
        },
        monthly_trend: [
          {
            sales_month: '2026-01-01',
            total_orders: 1,
            total_order_items: 2,
            total_units_sold: 3,
            monthly_net_revenue: 1975,
            monthly_discounts: 25,
          },
        ],
        top_products: [
          {
            product_id: 102,
            title: 'Grinder',
            category: 'Appliances',
            brand: 'Grind',
            order_count: 1,
            units_sold: 1,
            net_revenue: 1500,
            avg_selling_price: 1500,
          },
        ],
        category_performance: [
          {
            category: 'Appliances',
            products_with_sales: 2,
            total_orders: 2,
            total_units_sold: 2,
            total_discounts: 90,
            net_revenue: 2310,
            revenue_share_pct: 82.94,
          },
        ],
        customer_segments: [
          {
            segment: 'Consumer',
            customers_with_orders: 1,
            total_orders: 1,
            total_units_sold: 3,
            net_revenue: 1975,
            avg_order_value: 1975,
          },
        ],
      })

    renderPanel(10)
    expect(await screen.findByText(/Unable to load retail analytics/i)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Retry/i }))
    expect(await screen.findByText('Total Net Revenue')).toBeInTheDocument()
    expect(screen.getByText('Monthly Net Revenue Trend')).toBeInTheDocument()
    expect(screen.getByText('Revenue by Product Category')).toBeInTheDocument()
    expect(screen.getByText('Grinder')).toBeInTheDocument()
    expect(screen.getByText('Consumer')).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText('Date From'), {
      target: { value: '2026-01-01' },
    })
    await waitFor(() => {
      expect(spy).toHaveBeenLastCalledWith(
        10,
        expect.objectContaining({ date_from: '2026-01-01' }),
      )
    })
  })
})
