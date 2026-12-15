import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { AnalyticsPage } from './AnalyticsPage'
import { analyticsApi, projectsApi } from '../api/client'

vi.mock('../context/AuthContext', () => ({
  useAuth: () => ({
    user: {
      user_id: 1,
      email: 'ui01@example.com',
      full_name: 'UI01 Tester',
      workspace_id: 2,
      workspace_name: 'UI01 Workspace',
      created_at: '2026-12-14T00:00:00Z',
    },
    isLoading: false,
    isPreviewMode: false,
    logout: vi.fn(),
  }),
}))

function renderPage() {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={['/analytics']}>
        <AnalyticsPage />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('AnalyticsPage', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    globalThis.ResizeObserver = class ResizeObserver {
      observe() {}
      unobserve() {}
      disconnect() {}
    }
  })

  it('renders empty state when no projects exist', async () => {
    vi.spyOn(projectsApi, 'list').mockResolvedValue([])
    renderPage()
    await waitFor(() => {
      expect(screen.getByText('No projects yet')).toBeInTheDocument()
    })
  })

  it('renders error state when project loading fails', async () => {
    vi.spyOn(projectsApi, 'list').mockRejectedValue(new Error('Network down'))
    renderPage()
    await waitFor(() => {
      expect(screen.getByText('Failed to load projects')).toBeInTheDocument()
      expect(screen.getByText('Network down')).toBeInTheDocument()
    })
  })

  it('loads projects and renders AnalyticsDashboardPanel without duplicate navigation', async () => {
    vi.spyOn(projectsApi, 'list').mockResolvedValue([
      {
        project_id: 2,
        workspace_id: 2,
        name: 'ui01-auth-proj',
        description: 'UI01 project',
        dataset_count: 3,
        last_run_status: 'completed',
        last_run_at: '2026-12-14T18:00:01Z',
        created_at: '2026-12-14T00:00:00Z',
      },
    ])
    vi.spyOn(analyticsApi, 'overview').mockResolvedValue({
      kpis: {
        total_orders: 1,
        total_order_items: 1,
        total_units_sold: 1,
        gross_revenue: 10.0,
        total_discounts: 0.0,
        total_net_revenue: 10.0,
        avg_order_value: 10.0,
      },
      monthly_trend: [
        {
          sales_month: '2026-01-01',
          total_orders: 1,
          total_order_items: 1,
          total_units_sold: 1,
          monthly_net_revenue: 10.0,
          monthly_discounts: 0.0,
        },
      ],
      top_products: [
        {
          product_id: 1,
          title: 'Starter Widget',
          category: 'General',
          brand: '',
          units_sold: 1,
          net_revenue: 10.0,
          avg_selling_price: 10.0,
          order_count: 1,
        },
      ],
      category_breakdown: [],
      customer_segments: [],
      date_from: null,
      date_to: null,
    } as any)

    renderPage()
    await waitFor(() => {
      expect(screen.getByDisplayValue('ui01-auth-proj')).toBeInTheDocument()
      expect(screen.getByText('Starter Widget')).toBeInTheDocument()
      expect(screen.queryByRole('navigation', { name: 'Main navigation' })).not.toBeInTheDocument()
    })
  })
})
